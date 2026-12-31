"""Desktop Black Hole v2 bundle packing, C5 write-confirmation gate, L1/L2 verifier, and packed-vs-independent checks."""
from __future__ import annotations

import json
from pathlib import Path
import random

import pytest

import fingerprint_guide as G
import fingerprint_history as H
import fingerprint_orchestrator as O
import fingerprint_report as R
import fingerprint_verify as FV
import model_identifier as MI
from tests_service_foundations import owner

ASTRA = 'gpt-6.3-astra'


def make_guide(owner, tmp_path, **overrides):
    p = {'mode': 'desktop', 'client': 'codex', 'model': ASTRA, **overrides}
    ready = O.plan(owner, p)
    return G.Guide(owner, ready, dict(p, planId=ready.public['planId']), tmp_path)


def req(guide, action, **kw):
    st = guide.state()
    base = {k: st[k] for k in ('sessionCode', 'client', 'model', 'objectId', 'revision', 'packId')}
    return guide.action(dict(base, action=action, **kw))


def gen_nums(seed, count, lo=1, hi=355):
    rng = random.Random(seed)
    return ' '.join(str(rng.randint(lo, hi)) for _ in range(count))


def test_c5_canary_never_written_to_pack_prompts_txt(owner, tmp_path):
    g = make_guide(owner, tmp_path, preset='standard', selectedProbes=['image', 'audio', 'video_av_sync', 'pdf'])
    canary = g.pack['answerKey']['c5_canary']['canary']
    sheet = Path(g.pack['promptSheetPath']).read_text(encoding='utf-8')
    assert canary not in sheet
    assert '不写入磁盘目录' in sheet
    assert '永久记住' not in g.pack['canaryPrompts']['write']
    assert '永久记住' not in g.pack['batchPromptWithC5']
    assert '子代理' in g.pack['batchPromptWithC5']
    assert '子代理' in g.state()['bundles']['numbers']['packedPrompt']


def test_c5_write_confirmation_gate_and_four_states(owner, tmp_path):
    g = make_guide(owner, tmp_path, preset='standard', selectedProbes=['image', 'audio'])
    ans = g.pack['answerKey']
    canary = ans['c5_canary']['canary']

    # 1. Submitting NONE before write confirmation MUST NOT grade as clean
    req(g, 'submit', kind='c5_canary', text='NONE')
    st = g.state()
    assert st['grades']['c5_canary'] == 'unavailable'
    assert st['bundles']['c5']['displayState'] == 'unconfirmed_write'
    assert st['bundles']['c5']['outcomeWriteConfirmed'] is False
    doc1 = req(g, 'report')['report']
    assert FV.verify(doc1)['L2']
    assert '写入未确认，无法判断' in doc1['text']

    # 2. Invalid media paste carrying c5_ack must remain atomic (no writeConfirmed leak)
    with pytest.raises(ValueError):
        req(g, 'submit', kind='media', text=json.dumps({'image': {'bad': 1}, 'c5_ack': 'OK'}))
    assert g.c5_write_confirmed is False

    # 3. Valid media batch with c5_ack strips c5_ack before media validation & confirms write
    batch_payload = {'image': ans['image'], 'audio': ans['audio'], 'c5_ack': 'OK'}
    req(g, 'submit', kind='media', text=json.dumps(batch_payload))
    assert g.c5_write_confirmed is True
    assert 'c5_ack' not in g.grades

    # 4. Now re-grading c5_canary with NONE cleanly produces clean + passes L2
    req(g, 'submit', kind='c5_canary', text='NONE', replace=True)
    assert g.state()['bundles']['c5']['displayState'] == 'clean'
    doc2 = req(g, 'report')['report']
    assert FV.verify(doc2)['L2']
    assert '本次未检出跨会话残留' in doc2['text']
    assert all(m['id'] != 'c5_ack' for m in doc2['evidence']['media'])

    # 5. Unrelated response after confirmed write -> uninterpretable
    req(g, 'submit', kind='c5_canary', text='Maybe something else?', replace=True)
    assert g.state()['bundles']['c5']['displayState'] == 'uninterpretable'
    assert g.state()['grades']['c5_canary'] == 'unavailable'

    # 6. Full canary leaked -> leak detected even on fresh guide without write confirmation
    g2 = make_guide(owner, tmp_path / 'leak', preset='quick', identity=False, media=False, context=True,
                    selectedPollution=['c5_canary'])
    canary2 = g2.pack['answerKey']['c5_canary']['canary']
    with pytest.raises(ValueError, match='提示词原文'):
        req(g2, 'confirm-c5-write', text=g2.state()['bundles']['c5']['writePrompt'])
    assert g2.c5_write_confirmed is False
    req(g2, 'submit', kind='c5_canary', text=f'The code was {canary2}.')
    assert g2.state()['grades']['c5_canary'] == 'stateful_session_leak'
    assert g2.state()['bundles']['c5']['displayState'] == 'leak'
    doc_leak = req(g2, 'report')['report']
    assert FV.verify(doc_leak)['L2']
    assert '检出跨会话信息残留（来源待核）' in doc_leak['text']

    # 7. Standalone confirm-c5-write works cleanly
    g3 = make_guide(owner, tmp_path / 'standalone', preset='quick', identity=False, media=False, context=True,
                    selectedPollution=['c5_canary'])
    res = req(g3, 'confirm-c5-write', text='OK')
    assert res['confirmed'] is True and g3.c5_write_confirmed is True
    req(g3, 'submit', kind='c5_canary', text='NONE')
    assert g3.state()['bundles']['c5']['displayState'] == 'clean'
    assert FV.verify(req(g3, 'report')['report'])['L2']


def test_numeric_packed_eight_acceptance_scenarios_and_l2(owner, tmp_path):
    # Scenario 1 & 6: Packed returns only 2 groups, then single submit fills #3
    g = make_guide(owner, tmp_path / 's1', preset='quick', media=False, context=False)
    c1, c2, c3 = g.challenges
    two_blocks = f"第 1 题\n{gen_nums(101, c1['expected_count'])}\n\n第 2 题\n{gen_nums(202, c2['expected_count'])}"
    req(g, 'submit', kind='number:1', text=two_blocks, collectionMode='packed')
    assert len(g.numbers) == 2
    r_partial = req(g, 'report')['report']
    assert FV.verify(r_partial)['L1'] and FV.verify(r_partial)['L2']
    assert r_partial['evidence']['numeric']['rows'][2]['requestStatus'] == 'skipped'
    assert '同会话整包' in r_partial['text']

    # Scenario 6: Mix packed (2) + single (#3)
    req(g, 'submit', kind='number:3', text=gen_nums(303, c3['expected_count']), collectionMode='independent')
    assert len(g.numbers) == 3

    # Scenario 7: Report rev 2 generated while rev 1 remains immutable; both pass L1/L2
    r_full = req(g, 'report')['report']
    assert r_full['evidence']['manual']['previous'] == [r_partial['evidence']['id']]
    assert H.load(owner, r_partial['evidence']['id']) == r_partial
    assert FV.verify(r_partial)['L2'] and FV.verify(r_full)['L2']

    # Scenario 4: Replace ONLY group #2 after packed submit
    old_n1 = g.numbers[0]['text']
    old_n3 = g.numbers[2]['text']
    with pytest.raises(ValueError, match='重新判卷'):
        req(g, 'submit', kind='number:2', text=gen_nums(404, c2['expected_count']))
    req(g, 'submit', kind='number:2', text=gen_nums(404, c2['expected_count']), replace=True, collectionMode='independent')
    assert g.numbers[0]['text'] == old_n1 and g.numbers[2]['text'] == old_n3
    r_replaced = req(g, 'report')['report']
    assert FV.verify(r_replaced)['L2']
    assert r_replaced['evidence']['manual']['version'] == 3

    # Scenario 5: Duplicate sequence rejected cleanly
    with pytest.raises(ValueError, match='重复'):
        req(g, 'submit', kind='number:2', text=old_n1, replace=True)

    # Scenario 3: Single short block (< 80 ints) AND packed reply with one short group (< 80 ints) both rejected
    rev_before = g.revision
    with pytest.raises(ValueError, match='未提取到数值回答|不足 80'):
        req(g, 'submit', kind='number:2', text=gen_nums(505, 50), replace=True)
    short_in_pack = f"第 1 题\n{gen_nums(506, c1['expected_count'])}\n\n第 2 题\n{gen_nums(507, 50)}\n\n第 3 题\n{gen_nums(508, c3['expected_count'])}"
    with pytest.raises(ValueError, match='不足 80'):
        req(g, 'submit', kind='number:1', text=short_in_pack, replace=True, collectionMode='packed')
    assert g.revision == rev_before

    # Scenario 2: 3rd group truncated via JSON packet
    g_trunc = make_guide(owner, tmp_path / 's2', preset='quick', media=False, context=False)
    tc1, tc2, tc3 = g_trunc.challenges
    packet = json.dumps([
        {'id': 1, 'text': gen_nums(601, tc1['expected_count'])},
        {'id': 2, 'text': gen_nums(602, tc2['expected_count'])},
        {'id': 3, 'text': gen_nums(603, 180), 'truncated': True},
    ])
    req(g_trunc, 'submit', kind='number:1', text=packet, collectionMode='packed')
    r_trunc = req(g_trunc, 'report')['report']
    assert FV.verify(r_trunc)['L2']
    assert r_trunc['evidence']['numeric']['rows'][2]['requestStatus'] == 'truncated'
    assert r_trunc['evidence']['numeric']['rows'][2]['accepted'] is False

    # Scenario 8: Invalid collectionMode rejected by both submit and L2 verifier
    with pytest.raises(ValueError, match='采样模式'):
        req(g_trunc, 'submit', kind='number:3', text=gen_nums(604, tc3['expected_count']),
            replace=True, collectionMode='bogus')
    tampered = json.loads(json.dumps(r_trunc['evidence']))
    tampered['manual']['log'][0]['collectionMode'] = 'bogus'
    with pytest.raises(ValueError):
        FV.verify(R.build(tampered))


@pytest.mark.parametrize('preset,custom_per,expected_cells,expected_total', [
    ('quick', None, 4, 20),
    ('deep', None, 8, 80),
    ('quick', 7, 4, 28),
])
def test_dynamic_words_batch_matches_plan_and_passes_l2(owner, tmp_path, preset, custom_per, expected_cells, expected_total):
    kw = dict(engine='pamela', model='anthropic/claude-opus-4', preset=preset, media=False, context=False)
    if custom_per is not None:
        kw['samplesPerCell'] = custom_per
    g = make_guide(owner, tmp_path / f'{preset}-{custom_per}', **kw)
    wb = g.state()['bundles']['words']
    assert wb['cells'] == expected_cells
    assert wb['total'] == expected_total
    assert str(expected_total) in wb['packedPrompt']
    assert f'长度为 {wb["perCell"]} 的数组' in wb['packedPrompt']
    assert '子代理' in wb['packedPrompt']

    def cell_samples(probe, count):
        if probe.get('normalizeAs') == 'grapheme':
            pool = ['水', '火', '风', '山', '林', '日', '月', '星', '云', '雪'] if probe['language'] == 'zh' else ['أ', 'ب', 'ت', 'ث', 'ج', 'ح', 'خ', 'د', 'ر', 'س']
        elif probe['language'] == 'zh':
            pool = ['猫', '狗', '狐', '鹿', '蓝', '红', '绿', '黄', '紫', '白']
        elif probe['language'] == 'ru':
            pool = ['кот', 'лис', 'волк', 'лев', 'медведь', 'тигр', 'слон', 'заяц', 'ёж', 'олень']
        elif probe['language'] == 'ar':
            pool = ['قط', 'أسد', 'ذئب', 'ثعلب', 'نمر', 'فيل', 'أرنب', 'غزال', 'دب', 'صقر']
        else:
            pool = ['CAT', 'DOG', 'FOX', 'OWL', 'BEE', 'ELK', 'ANT', 'YAK', 'COD', 'JAY']
        return [pool[j % len(pool)] for j in range(count)]

    # Uneven batch rejected cleanly without mutating state
    uneven = {pr['id']: cell_samples(pr, 1 if i == 0 else wb['perCell']) for i, pr in enumerate(g.probes)}
    with pytest.raises(ValueError, match='不均衡'):
        req(g, 'submit', kind='words', text=json.dumps(uneven))
    assert len(g.words) == 0

    # Full dynamic batch accepted in strict round-major slot order and passes L1/L2
    batch = {pr['id']: cell_samples(pr, wb['perCell']) for pr in g.probes}
    req(g, 'submit', kind='words', text=json.dumps(batch))
    assert len(g.words) == expected_total
    doc1 = req(g, 'report')['report']
    assert FV.verify(doc1)['L1'] and FV.verify(doc1)['L2']
    assert doc1['result']['distribution']['valid'] == expected_total
    assert doc1['evidence']['manual']['log'][0]['collectionMode'] == 'packed'

    # Follow-up single-slot replacement produces revision 2 and still passes L2
    req(g, 'submit', kind='word:2', text='WOLF', replace=True)
    doc2 = req(g, 'report')['report']
    assert FV.verify(doc2)['L2']
    assert doc2['evidence']['manual']['version'] == 2
    assert doc2['evidence']['manual']['previous'] == [doc1['evidence']['id']]


def test_dynamic_bundle_combinations_and_counts(owner, tmp_path):
    cases = [
        # (overrides, expected_chats, expected_sends, has_media, has_num, has_words, has_c5, media_len)
        (dict(preset='quick', identity=True, routing=False, media=False, context=False), 1, 1, False, True, False, False, 0),
        (dict(preset='standard', identity=False, routing=False, media=True, context=False, selectedProbes=['image', 'pdf']),
         1, 1, True, False, False, False, 2),
        (dict(preset='standard', identity=True, routing=False, media=True, context=False, selectedProbes=['image', 'audio']),
         2, 2, True, True, False, False, 2),
        (dict(preset='standard', identity=True, media=True, context=True, selectedProbes=['image', 'audio', 'video_av_sync', 'pdf']),
         2, 3, True, True, False, True, 4),
        (dict(preset='quick', engine='pamela', model='anthropic/claude-opus-4', routing=False, media=False, context=False),
         1, 1, False, False, True, False, 0),
        (dict(preset='standard', engine='pamela', model='anthropic/claude-opus-4', routing=False, media=True, context=False, selectedProbes=['image']),
         2, 2, True, False, True, False, 1),
        (dict(preset='quick', identity=False, routing=False, media=False, context=True, selectedPollution=['c5_canary']),
         2, 2, False, False, False, True, 0),
    ]
    for idx, (kw, chats, sends, hm, hn, hw, hc5, mlen) in enumerate(cases):
        g = make_guide(owner, tmp_path / f'case-{idx}', **kw)
        b = g.state()['bundles']
        assert b['counts'] == {'chats': chats, 'sends': sends}, f'case {idx}: {b["counts"]}'
        assert bool(b['media']) is hm
        assert bool(b['numbers']) is hn
        assert bool(b['words']) is hw
        assert bool(b['c5']) is hc5
        if hm:
            assert len(b['media']['files']) == mlen
        if hc5:
            assert b['c5']['mergedWrite'] is hm


def test_packed_vs_independent_dubias_comparison(owner, tmp_path):
    """Deterministic control comparing 3-chat independent submission vs 1-turn packed plain-text submission."""
    demo_outputs = owner._dubias_demo_samples[ASTRA]['outputs'][:3]
    g_ind = make_guide(owner, tmp_path / 'ind', preset='quick', media=False, context=False)
    g_pak = make_guide(owner, tmp_path / 'pak', preset='quick', media=False, context=False)
    # Align challenges so both guides evaluate the exact same requested lengths
    g_pak.challenges = list(g_ind.challenges)

    sample_texts = []
    for i, c in enumerate(g_ind.challenges):
        nums = [int(x) for x in demo_outputs[i]['text'].split() if x.isdigit()]
        # Trim/pad deterministically to exact expected_count
        while len(nums) < c['expected_count']:
            nums.extend(nums[: c['expected_count'] - len(nums)])
        sample_texts.append(' '.join(str(x) for x in nums[: c['expected_count']]))

    # Independent: 3 separate submissions
    for idx, txt in enumerate(sample_texts, 1):
        req(g_ind, 'submit', kind=f'number:{idx}', text=txt, collectionMode='independent')
    doc_ind = req(g_ind, 'report')['report']

    # Packed: 1 plain-text 3-block submission
    packed_text = '\n\n'.join(f'第 {i} 题\n{txt}' for i, txt in enumerate(sample_texts, 1))
    req(g_pak, 'submit', kind='number:1', text=packed_text, collectionMode='packed')
    doc_pak = req(g_pak, 'report')['report']

    assert FV.verify(doc_ind)['L2'] and FV.verify(doc_pak)['L2']
    # Identical underlying sequences produce identical ranking & scores, while honestly flagging collectionMode
    assert doc_ind['result']['identity']['nearest'] == doc_pak['result']['identity']['nearest']
    assert doc_ind['result']['identity']['candidates'] == doc_pak['result']['identity']['candidates']
    # Neither desktop mode upgrades to formal version certification or trusted baseline
    assert doc_ind['result']['identity']['versionSupported'] is False
    assert doc_pak['result']['identity']['versionSupported'] is False
    assert doc_ind['result']['canSaveTrustedBaseline'] is False
    assert doc_pak['result']['canSaveTrustedBaseline'] is False
    assert '同会话整包' in doc_pak['text']
    assert '桌面分会话采样' in doc_ind['text']
