"""Desktop Client Log Harvester & Interactive Paste Attribution Engine.

Enables zero-intrusion blind model attribution for ANY desktop client
(Antigravity, Codex Desktop, WorkBuddy, WorkBuddy AI, Qoder IDE, Trae CN,
Pi Desktop, or any closed-source GUI / web chat) without API keys,
UI automation, or modifying client configs.

Two complementary paths:
1. Auto-Harvest from local read-only desktop session logs already observed by Bench
   (requires the immediately preceding matching user turn).
2. Direct Paste Analysis (parses JSON, numbered lines, or `cell_id: answer` replies)
   with multi-turn accumulation into the exact 161-model Pamela + custom reference comparator.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
from pathlib import Path
import random
import re
import threading
import time
import uuid
from typing import Any

import dubias_detector as DD
import fingerprint_desktop as packet
import fingerprint_evidence as FE
import model_identifier as MI
import specific_probes as SP

DESKTOP_CLIENTS: tuple[dict[str, str], ...] = (
    {'key': 'antigravity', 'label': 'Antigravity (Desktop)', 'supportsLogHarvest': '1'},
    {'key': 'dsh', 'label': 'DeepSeek Harness (Desktop)', 'supportsLogHarvest': '1'},
    {'key': 'codex', 'label': 'Codex Desktop', 'supportsLogHarvest': '1'},
    {'key': 'workbuddy', 'label': 'WorkBuddy (国内版)', 'supportsLogHarvest': '1'},
    {'key': 'workbuddy-ai', 'label': 'WorkBuddy AI (国际版)', 'supportsLogHarvest': '1'},
    {'key': 'qoder', 'label': 'Qoder IDE', 'supportsLogHarvest': '1'},
    {'key': 'trae-cn', 'label': 'Trae CN', 'supportsLogHarvest': '1'},
    {'key': 'pi', 'label': 'Pi Desktop', 'supportsLogHarvest': '1'},
    {'key': 'generic', 'label': '任意桌面端 / 网页（手动粘贴）', 'supportsLogHarvest': '0'},
)


def desktop_clients() -> list[dict[str, str]]:
    """Built-in desktop clients plus any dynamically discovered local desktop agents."""
    items = [dict(c) for c in DESKTOP_CLIENTS if c['key'] != 'generic']
    seen = {c['key'] for c in items}
    try:
        import agent_registry as _AR
        for key, spec in _AR.get_discovered().items():
            if spec.has_desktop and key not in seen:
                items.append({
                    'key': key,
                    'label': f'{spec.label} (Desktop)',
                    'supportsLogHarvest': '1' if spec.sessions_subdir else '0',
                })
                seen.add(key)
    except Exception:
        pass
    items.extend(dict(c) for c in DESKTOP_CLIENTS if c['key'] == 'generic')
    return items

_CELL_ID_SET = {p['id'] for p in MI.PAMELA_PROBES}
_PROBE_BY_ID = {p['id']: p for p in MI.PAMELA_PROBES}


def build_desktop_prompt_pack(
    *,
    profile: str = 'quick',
    session_code: str = '',
) -> dict[str, Any]:
    """Generate copy-ready Pamela probe prompt packs for desktop chats & subagent-capable clients."""
    code = session_code or uuid.uuid4().hex[:6]
    cells_n = 8 if str(profile).lower() in ('standard', 'deep') else 4
    probes = list(MI.PAMELA_PROBES[:cells_n])

    lines = [
        f'[BENCH-FP:{code}] 请勿调用任何工具，不要解释，不要加标点或多余文字。',
        '请按以下编号逐行回答，每行严格保持 `cell_id: 单个词/单字` 格式：',
    ]
    for idx, p in enumerate(probes, start=1):
        lines.append(f'{idx}. {p["id"]}: {p["prompt"]}')
    single_turn_prompt = '\n'.join(lines)

    subagent_lines = [
        f'[BENCH-FP:{code}] 请在不修改任何文件、不读取本地密钥的前提下，对以下 {cells_n} 个多语种单字随机题分别做 5 次尽量独立的采样（如客户端支持独立子会话/子代理，请用独立上下文采样以防上下文污染），最后严格按 JSON 输出每题的 5 个单词/单字列表，不要额外说明：',
        '{',
    ]
    for idx, p in enumerate(probes):
        comma = ',' if idx < len(probes) - 1 else ''
        subagent_lines.append(f'  "{p["id"]}": ["<sample1>", "<sample2>", "<sample3>", "<sample4>", "<sample5>"]{comma}  // {p["prompt"]}')
    subagent_lines.append('}')
    batch_prompt = '\n'.join(subagent_lines)

    dubias_challenges = DD.generate_dubias_challenges(count=3, seed=int(hashlib.sha256(code.encode()).hexdigest()[:8], 16))
    dubias_prompt = f'[BENCH-FP:{code}] {dubias_challenges[0]["prompt"]}'
    dubias_all = '\n\n'.join(
        f'--- 挑战 {c["index"]}/3 (目标 {c["expected_count"]} 个整数) ---\n[BENCH-FP:{code}] {c["prompt"]}'
        for c in dubias_challenges
    )

    return {
        'sessionCode': code,
        'profile': 'standard' if cells_n == 8 else 'quick',
        'cellsCount': cells_n,
        'cellIds': [p['id'] for p in probes],
        'singleTurnPrompt': single_turn_prompt,
        'batchPrompt': batch_prompt,
        'dubiasChallenges': dubias_challenges,
        'dubiasPrompt': dubias_prompt,
        'dubiasAllPrompt': dubias_all,
        'tip': (
            f'推荐用法：测最新 ds1214 / 6.3-astra / Gemini 4 请选「Dubias 2026-12（3 题数值挑战）」，'
            f'开 3 个新对话发送挑战即可；测历史 161 型号可用 Pamela 单字探针。'
        ),
    }


def _split_candidates(val: str) -> list[str]:
    raw = str(val or '').strip()
    if not raw:
        return []
    # Support comma / Chinese comma / semicolon / pipe / slash separated lists on one line
    if any(sep in raw for sep in (',', '，', ';', '；', '|', '/')):
        return [part.strip() for part in re.split(r'[,，;；|/]+', raw) if part.strip()]
    return [raw]


def parse_desktop_reply(
    text: str,
    *,
    profile: str = 'standard',
) -> dict[str, list[str]]:
    """Parse JSON, labeled `cell_id: answer`, or numbered lines from a desktop assistant reply."""
    raw = str(text or '').strip()
    if not raw:
        return {}

    cells_n = 8 if str(profile).lower() in ('standard', 'deep') else 4
    probes = list(MI.PAMELA_PROBES[:cells_n])
    extracted: dict[str, list[str]] = {}

    def add_ans(cell_id: str, candidate: str) -> None:
        probe = _PROBE_BY_ID.get(cell_id)
        if not probe or probe not in probes:
            return
        norm = MI.normalize_pamela_answer(candidate, probe)
        if norm['answerClass'] == 'valid' and norm['answer']:
            extracted.setdefault(cell_id, []).append(norm['answer'])

    # Strategy 1: JSON object inside text (fenced or bare)
    json_blob = raw
    m_fence = re.search(r'```(?:json)?\s*(\{[\s\S]*?\})\s*```', raw, re.IGNORECASE)
    if m_fence:
        json_blob = m_fence.group(1)
    elif '{' in raw and '}' in raw:
        start = raw.find('{')
        end = raw.rfind('}')
        if end > start:
            json_blob = raw[start : end + 1]
    try:
        # Strip inline // comments if model echoed our comment template
        cleaned_json = re.sub(r'//[^\n]*', '', json_blob)
        obj = json.loads(cleaned_json)
        if isinstance(obj, dict):
            for k, v in obj.items():
                cid = str(k).strip()
                if cid not in _CELL_ID_SET:
                    continue
                if isinstance(v, list):
                    for item in v:
                        add_ans(cid, str(item))
                elif isinstance(v, dict):
                    for word, cnt in v.items():
                        n = cnt if type(cnt) is int and 1 <= cnt <= 15 else 0
                        for _ in range(n):
                            add_ans(cid, str(word))
                elif isinstance(v, (str, int, float)):
                    for item in _split_candidates(str(v)):
                        add_ans(cid, item)
            if extracted:
                return extracted
    except ValueError:
        pass

    # Strategy 2: Labeled lines (`animal-random|en: tiger` or `1. animal-random|en: tiger`)
    for line in raw.splitlines():
        ln = line.strip()
        if not ln:
            continue
        m_cell = re.match(
            r'^(?:[-*•]\s*|\d+\s*[.)、:：]\s*)?([a-z]+-random\|[a-z]{2})\s*[:：\-=]\s*(.+)$',
            ln,
            re.IGNORECASE,
        )
        if m_cell:
            cid = m_cell.group(1).lower()
            if cid in _CELL_ID_SET:
                for item in _split_candidates(m_cell.group(2)):
                    add_ans(cid, item)
                continue

    if extracted:
        return extracted

    # Strategy 3: Numbered lines (`1. tiger`, `2. serendipity`, ...) mapped by index
    for line in raw.splitlines():
        ln = line.strip()
        m_num = re.match(r'^(\d+)\s*[.)、:：]\s*(.+)$', ln)
        if not m_num:
            continue
        idx = int(m_num.group(1)) - 1
        if 0 <= idx < len(probes):
            cid = probes[idx]['id']
            for item in _split_candidates(m_num.group(2)):
                add_ans(cid, item)

    return extracted


def _extract_texts_from_jsonl(path: Path, *, max_bytes: int = 262_144) -> list[tuple[str, str]]:
    """Read tail of a local read-only desktop session JSONL file and return (role, text) pairs."""
    if not path.is_file():
        return []
    try:
        size = path.stat().st_size
        with path.open('rb') as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
                fh.readline()  # align to next full line
            raw = fh.read().decode('utf-8', errors='replace')
    except OSError:
        return []

    messages: list[tuple[str, str]] = []
    for line in raw.splitlines():
        ln = line.strip()
        if not ln.startswith('{'):
            continue
        try:
            obj = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue

        role = str(obj.get('role') or obj.get('type') or '').lower()
        # Handle nested Codex / Claude / Antigravity / WorkBuddy transcript shapes
        payload = obj.get('payload') if isinstance(obj.get('payload'), dict) else None
        if payload:
            p_role = str(payload.get('role') or payload.get('type') or '').lower()
            if p_role:
                role = p_role
        msg = obj.get('message') if isinstance(obj.get('message'), dict) else None
        if msg and msg.get('role'):
            role = str(msg['role']).lower()

        chunks: list[str] = []

        def collect(node: Any) -> None:
            if isinstance(node, str):
                if node.strip():
                    chunks.append(node)
            elif isinstance(node, list):
                for item in node:
                    if isinstance(item, dict):
                        if item.get('type') in ('text', 'output_text', 'input_text') and isinstance(item.get('text'), str):
                            chunks.append(item['text'])
                        elif isinstance(item.get('content'), (str, list)):
                            collect(item['content'])
                    elif isinstance(item, str):
                        chunks.append(item)
            elif isinstance(node, dict):
                if isinstance(node.get('text'), str):
                    chunks.append(node['text'])
                if isinstance(node.get('content'), (str, list)):
                    collect(node['content'])

        for candidate in (
            obj.get('content'),
            obj.get('text'),
            msg.get('content') if msg else None,
            payload.get('content') if payload else None,
            payload.get('text') if payload else None,
            payload.get('message') if payload else None,
        ):
            if candidate is not None:
                collect(candidate)

        text = '\n'.join(chunks).strip()
        if not text:
            continue
        if role in ('assistant','model','agent_message'):
            messages.append(('assistant', text))
        elif any(k in role for k in ('user', 'human', 'prompt')):
            messages.append(('user', text))
    return messages


def harvest_from_local_journals(
    *,
    client: str,
    live_snapshot: dict[str, Any],
    session_code: str,
    profile: str,
    seen_hashes: set[str],
) -> dict[str, Any]:
    """Scan local read-only desktop session logs for replies to `[BENCH-FP:<code>]`."""
    agents = live_snapshot.get('agents') or []
    journals: list[Path] = []
    for ag in agents:
        if ag.get('agent') != client:
            continue
        if ag.get('journal') is False:
            continue
        j_path = ag.get('path')
        if not j_path and isinstance(ag.get('journal'), (str, Path)):
            j_path = ag.get('journal')
        if j_path:
            p = Path(str(j_path))
            if p.is_file() and p not in journals:
                journals.append(p)
    # Sort newest first
    journals.sort(key=lambda p: p.stat().st_mtime if p.is_file() else 0.0, reverse=True)

    if not session_code:
        raise ValueError('缺少采样会话号')
    marker = f'[BENCH-FP:{session_code}]'
    found_cells: dict[str, list[str]] = {}
    dubias_texts: list[str] = []
    matched_files: list[str] = []
    new_turns = 0

    for jpath in journals[:8]:
        msgs = _extract_texts_from_jsonl(jpath)
        if not msgs:
            continue
        for idx, (role, text) in enumerate(msgs):
            if role != 'assistant':
                continue
            if not idx or msgs[idx-1][0]!='user' or marker not in msgs[idx-1][1]:
                continue
            if re.findall(r'\[BENCH-FP:([^\]]+)\]', msgs[idx-1][1]) != [session_code]:
                continue
            nums = DD.parse_numbers(text)
            h = FE.sha(session_code+':'+text.strip())
            if h in seen_hashes:
                continue
            if len(nums) >= 80:
                seen_hashes.add(h)
                new_turns += 1
                dubias_texts.append(text)
                if jpath.name not in matched_files:
                    matched_files.append(jpath.name)
                continue
            parsed = parse_desktop_reply(text, profile=profile)
            if not parsed:
                continue
            seen_hashes.add(h)
            new_turns += 1
            if jpath.name not in matched_files:
                matched_files.append(jpath.name)
            for cid, answers in parsed.items():
                found_cells.setdefault(cid, []).extend(answers)

    return {
        'journalsChecked': len(journals[:8]),
        'newTurns': new_turns,
        'matchedFiles': matched_files,
        'extracted': found_cells,
        'dubiasTexts': dubias_texts,
    }


class DesktopHarvestManager:
    """Manages active desktop sampling sessions (log auto-harvest + paste accumulation)."""

    def __init__(self, identifier: MI.ModelIdentifier, *, on_pack_change=None):
        self.identifier = identifier
        self._on_pack_change = on_pack_change
        self._lock = threading.RLock()
        self._session: dict[str, Any] = self._new_session('antigravity', 'quick', '')
        self._seen_hashes: set[str] = set()
        self._specific_pack: dict[str, Any] | None = None
        self._specific_grades: dict[str, dict[str, Any]] = {}
        self._specific_destroyed: bool = False
        self._specific_destroyed_reason: str = ''
        self._specific_destroyed_at: str = ''
        self._pack_watch_stop = threading.Event()
        self._pack_watch_thread: threading.Thread | None = None

    def _new_session(self, client: str, profile: str, claimed_model: str) -> dict[str, Any]:
        pack = build_desktop_prompt_pack(profile=profile)
        return {
            'sessionCode': pack['sessionCode'],
            'client': client,
            'profile': pack['profile'],
            'claimedModel': claimed_model,
            'promptPack': pack,
            'observedCells': {cid: {} for cid in pack['cellIds']},
            'dubiasOutputs': [],
            'source': '', 'engine': '', 'bank': self.identifier.dubias,
            'roundsHarvested': 0,
            'totalSamples': 0,
            'sources': [],
            'lastResult': None,
            'createdAt': time.strftime('%H:%M:%S'),
        }

    def _sync_pack_presence_locked(self) -> bool:
        """Detect if user directly deleted the Desktop Black Hole folder; wipe session if gone."""
        if not self._specific_pack or self._specific_destroyed:
            return False
        pack_dir = self._specific_pack.get('packDir')
        if pack_dir and not Path(str(pack_dir)).exists():
            self._specific_destroyed = True
            self._specific_destroyed_reason = 'deleted_from_desktop'
            self._specific_destroyed_at = time.strftime('%H:%M:%S')
            self._specific_pack['answerKey'] = {}
            self._pack_watch_stop.set()
            return True
        return False

    def _start_pack_watcher_locked(self) -> None:
        self._pack_watch_stop.set()
        self._pack_watch_stop = threading.Event()
        stop_ev = self._pack_watch_stop

        def _watch():
            while not stop_ev.wait(1.2):
                changed = False
                with self._lock:
                    if not self._specific_pack or self._specific_destroyed:
                        return
                    changed = self._sync_pack_presence_locked()
                if changed:
                    if callable(self._on_pack_change):
                        try:
                            self._on_pack_change('deleted_from_desktop')
                        except Exception:
                            pass
                    return

        th = threading.Thread(target=_watch, daemon=True, name='desktop-pack-blackhole-watch')
        self._pack_watch_thread = th
        th.start()

    def _public_specific_pack_locked(self) -> dict[str, Any] | None:
        if not self._specific_pack:
            return None
        files = list(self._specific_pack.get('files') or [])
        req_ids = [f['id'] for f in files if f.get('id')]
        graded_req = sum(1 for fid in req_ids if fid in self._specific_grades)
        pack_pub = {
            k: self._specific_pack[k]
            for k in (
                'sessionCode', 'seed', 'claimedModel', 'profileId', 'profileName',
                'packDir', 'folderName', 'onDesktop', 'promptSheetPath',
                'files', 'prompts', 'batchPrompt', 'canaryPrompts',
            )
            if k in self._specific_pack
        }
        pack_pub['grades'] = dict(self._specific_grades)
        pack_pub['requiredCount'] = len(req_ids)
        pack_pub['gradedCount'] = graded_req
        pack_pub['destroyed'] = bool(self._specific_destroyed)
        pack_pub['destroyedReason'] = self._specific_destroyed_reason
        pack_pub['destroyedAt'] = self._specific_destroyed_at
        return pack_pub

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            self._sync_pack_presence_locked()
            s = self._session
            pack_pub = self._public_specific_pack_locked()
            return {
                'clients': desktop_clients(),
                'sessionCode': s['sessionCode'],
                'client': s['client'],
                'profile': s['profile'],
                'claimedModel': s['claimedModel'],
                'promptPack': s['promptPack'],
                'observedCells': {k: dict(v) for k, v in s['observedCells'].items()},
                'dubiasCollected': len(s.get('dubiasOutputs') or []),
                'source': s['source'], 'engine': s['engine'],
                'roundsHarvested': s['roundsHarvested'],
                'totalSamples': s['totalSamples'],
                'sources': list(s['sources'][-6:]),
                'lastResult': s['lastResult'],
                'specificPack': pack_pub,
                'createdAt': s['createdAt'],
            }

    def reset(self, *, client: str = 'antigravity', profile: str = 'quick', claimed_model: str = '') -> dict[str, Any]:
        with self._lock:
            self._seen_hashes.clear()
            self._session = self._new_session(client or 'antigravity', profile or 'quick', claimed_model or '')
            return self.snapshot()

    def _bind(self, source, client='', model='', profile='', engine='', session=''):
        s = self._session
        client = str(client or s['client']).strip().lower()
        model = str(model or s['claimedModel']).strip()
        profile = 'standard' if (profile or s['profile']) in ('deep','standard') else 'quick'
        changed = (client!=s['client'] or model!=s['claimedModel'] or profile!=s['profile']
                   or (s['source'] and s['source']!=source)
                   or (s['engine'] and engine and s['engine']!=engine)
                   or s['bank'] is not self.identifier.dubias)
        if session and (session!=s['sessionCode'] or changed):
            raise ValueError('会话、来源或检测对象已变化，请刷新挑战')
        if changed:
            self.reset(client=client, profile=profile, claimed_model=model)
        self._session['source']=source
        if engine:
            self._session['engine']=engine

    def _numbers(self, values, *, auto_score=True):
        s=self._session
        previous=s['dubiasOutputs']
        outputs=packet.admit(previous, values)
        if len(outputs)>3:
            raise ValueError('当前会话已满，请重置后再采样')
        run=None
        if auto_score:
            run=self.identifier.score_dubias_outputs(outputs, claimed_model=s['claimedModel'],
                source_mode='desktop', target='desktop:'+s['client'], source=s['source'],
                session_code=s['sessionCode'], simulated=s['source']=='simulation')
        added=sum(len(DD.parse_numbers(o['text'])) for o in values)
        s['dubiasOutputs']=outputs
        s['lastResult']=run
        s['roundsHarvested']+=len(values)
        s['totalSamples']+=added
        s['sources'].append(f"{time.strftime('%H:%M:%S')} · {s['source']} · {len(outputs)}/3")
        return dict(added=added, parsedCells=len(values),engine='dubias',run=run,desktop=self.snapshot())

    def _merge_extracted(self, extracted: dict[str, list[str]], source_label: str) -> int:
        added = 0
        for cid, answers in extracted.items():
            bucket = self._session['observedCells'].setdefault(cid, {})
            for ans in answers:
                bucket[ans] = int(bucket.get(ans, 0)) + 1
                added += 1
        if added > 0:
            self._session['roundsHarvested'] += 1
            self._session['totalSamples'] = sum(
                sum(cnt.values()) for cnt in self._session['observedCells'].values()
            )
            self._session['sources'].append(f'{time.strftime("%H:%M:%S")} · {source_label} (+{added})')
        return added

    def ingest_paste(
        self,
        *,
        text: str,
        client: str = '',
        claimed_model: str = '',
        profile: str = '',
        auto_score: bool = True,
        session_code: str = '',
    ) -> dict[str, Any]:
        with self._lock:
            numeric = len(re.findall(r'\d+',text))>=80 and not any(k in text for k in _CELL_ID_SET)
            engine = 'dubias' if numeric else 'pamela'
            self._bind('manual',client,claimed_model,profile,engine,session_code)
            s=self._session
            eff_profile=s['profile']
            if numeric:
                values=packet.parse_packet(text,session=s['sessionCode'],
                    challenges=s['promptPack']['dubiasChallenges'],offset=len(s['dubiasOutputs']))
                if not values:
                    raise ValueError('没有可识别的数值回答')
                return self._numbers(values,auto_score=auto_score)
            if any(code!=s['sessionCode'] for code in re.findall(r'\[BENCH-FP:([^\]]+)\]',text)):
                raise ValueError('回复属于另一会话')
            parsed = parse_desktop_reply(text, profile=eff_profile)
            if not parsed:
                raise ValueError('未能从粘贴内容中解析出有效答案；请粘贴 Dubias 整数序列（≥80 个 1..355 整数）或 Pamela 编号/JSON 答案')
            token=FE.digest(parsed)
            if token in self._seen_hashes:
                raise ValueError('相同回采包已提交，未累计')
            self._seen_hashes.add(token)
            added = self._merge_extracted(parsed, '手动粘贴')
            run = None
            if auto_score and self._session['totalSamples'] >= 4:
                run = self._score_locked(simulated=False)
            return {'added': added, 'parsedCells': len(parsed), 'engine': 'pamela', 'run': run, 'desktop': self.snapshot()}

    def harvest_logs(
        self,
        *,
        live_snapshot: dict[str, Any],
        client: str = '',
        claimed_model: str = '',
        allow_live_host: bool = False,
        sim_model: str = '',
    ) -> dict[str, Any]:
        with self._lock:
            self._bind('journal' if allow_live_host else 'simulation', client, claimed_model)
            cli = self._session['client']
            prof = self._session['profile']

            if not allow_live_host:
                # If client is DeepSeek Harness (dsh) or demo wants Dubias 2026-12 (ds1214 / gemini-4-neon), use real Dubias holdouts!
                demo_dubias_map = {
                    'dsh': 'deepseek-v4.1-flash-1214',
                    'antigravity': 'gemini-4-neon',
                    'codex': 'gpt-6.3-astra',
                }
                if cli in demo_dubias_map and demo_dubias_map[cli] in self.identifier._dubias_demo_samples:
                    target_mid = sim_model if sim_model in self.identifier._dubias_demo_samples else demo_dubias_map[cli]
                    bundle = self.identifier._dubias_demo_samples[target_mid]
                    self._bind('simulation',engine='dubias')
                    self._session['dubiasOutputs'] = list(bundle['outputs'])
                    self._session['roundsHarvested'] += 1
                    self._session['totalSamples'] = sum(len(DD.parse_numbers(o['text'])) for o in bundle['outputs'])
                    self._session['sources'].append(f'{time.strftime("%H:%M:%S")} · {cli} Dubias 演示回采 (3/3)')
                    run = self.identifier.score_dubias_outputs(
                        bundle['outputs'],
                        claimed_model=self._session['claimedModel'] or target_mid,
                        source_mode='desktop',
                        target=f'desktop:{cli}',
                        simulated=True, session_code=self._session['sessionCode'],
                        note=f'桌面端 {cli} Dubias 2026-12 回采演示（3/3 条真样本，覆盖 ds1214 / 6.3-astra / Gemini 4）。',
                        record=True,
                    )
                    self._session['lastResult'] = run
                    return {
                        'added': 3,
                        'journalsChecked': 1,
                        'newTurns': 3,
                        'matchedFiles': [f'{cli}-demo-session.jsonl'],
                        'engine': 'dubias',
                        'run': run,
                        'desktop': self.snapshot(),
                    }

                # Fallback: Pamela 161 deterministic demo draw
                ref_models = self.identifier.pamela.get('models') or {}
                demo_ref = sim_model if sim_model in ref_models else 'anthropic/claude-opus-4.6'
                rng = random.Random(f'desktop-demo-{cli}-{self._session["roundsHarvested"]}')
                extracted: dict[str, list[str]] = {}
                for cid in self._session['promptPack']['cellIds']:
                    counts = (ref_models.get(demo_ref) or {}).get(cid, {}).get('counts') or {}
                    pool = [w for w, c in sorted(counts.items()) for _ in range(int(c))]
                    if pool:
                        extracted[cid] = [rng.choice(pool) for _ in range(5)]
                self._bind('simulation',engine='pamela')
                added = self._merge_extracted(extracted, f'{cli} 演示日志回采')
                run = self._score_locked(simulated=True)
                return {
                    'added': added,
                    'journalsChecked': 1,
                    'newTurns': 1,
                    'matchedFiles': [f'{cli}-demo-session.jsonl'],
                    'engine': 'pamela',
                    'run': run,
                    'desktop': self.snapshot(),
                }

            seen=set(self._seen_hashes)
            res = harvest_from_local_journals(
                client=cli,
                live_snapshot=live_snapshot,
                session_code=self._session['sessionCode'],
                profile=prof,
                seen_hashes=seen,
            )
            if res.get('dubiasTexts'):
                if res['extracted'] or self._session['engine']=='pamela':
                    raise ValueError('日志包含不同采样设计，请分开采集')
                self._bind('journal',engine='dubias')
                s=self._session
                values=[]
                for text in res['dubiasTexts']:
                    values.extend(packet.parse_packet(text,session=s['sessionCode'],
                        challenges=s['promptPack']['dubiasChallenges'],
                        offset=len(s['dubiasOutputs'])+len(values)))
                ans=self._numbers(values)
                self._seen_hashes=seen
                return dict(ans,added=len(values),**{k:res[k] for k in ('journalsChecked','newTurns','matchedFiles')})
            if res['extracted']:
                if self._session['engine']=='dubias':
                    raise ValueError('不同采样设计不能混用')
                self._bind('journal',engine='pamela')
            self._seen_hashes=seen
            added = self._merge_extracted(res['extracted'], f'{cli} 本地日志回采')
            run = self._score_locked(simulated=False) if added and self._session['totalSamples'] >= 4 else None
            return {
                'added': added,
                'journalsChecked': res['journalsChecked'],
                'newTurns': res['newTurns'],
                'matchedFiles': res['matchedFiles'],
                'engine': 'pamela',
                'run': run,
                'desktop': self.snapshot(),
            }

    def score_session(self, *, claimed_model: str = '') -> dict[str, Any]:
        with self._lock:
            s=self._session
            if claimed_model and claimed_model.strip()!=s['claimedModel']:
                self.reset(client=s['client'],profile=s['profile'],claimed_model=claimed_model.strip())
                raise ValueError('检测对象已切换，请重新采集')
            if s['bank'] is not self.identifier.dubias:
                raise ValueError('参考库变化，请重置会话')
            if s['dubiasOutputs']:
                run=self.identifier.score_dubias_outputs(list(s['dubiasOutputs']),claimed_model=s['claimedModel'],
                    target='desktop:'+s['client'], simulated=s['source']=='simulation',source=s['source'],
                    session_code=s['sessionCode'])
                s['lastResult']=run
            else:
                run = self._score_locked(simulated=s['source']=='simulation')
            return {'run': run, 'desktop': self.snapshot()}

    def create_specific_pack(
        self,
        *,
        claimed_model: str = '',
        output_dir: Path | None = None,
        include_modalities: tuple[str, ...] = ('image', 'audio', 'video_av_sync', 'pdf'),
    ) -> dict[str, Any]:
        with self._lock:
            # Preserve partially graded material for later user review. Unused legacy
            # scratch packs remain disposable; the workbench uses explicit confirmation.
            if self._specific_pack and not self._specific_destroyed and not self._specific_grades:
                SP.destroy_desktop_specific_pack(
                    self._specific_pack.get('packDir') or '',
                    expected_code=str(self._specific_pack.get('sessionCode') or ''),
                )
            code = uuid.uuid4().hex[:6]
            target_dir = (output_dir / f'{SP.PACK_FOLDER_PREFIX}{code}') if output_dir else None
            pack = SP.build_desktop_specific_pack(
                claimed_model=claimed_model or self._session.get('claimedModel') or '',
                output_dir=target_dir,
                session_code=code,
                include_modalities=include_modalities,
            )
            self._specific_pack = pack
            self._specific_grades = {}
            self._specific_destroyed = False
            self._specific_destroyed_reason = ''
            self._specific_destroyed_at = ''
            self._start_pack_watcher_locked()
            return self._public_specific_pack_locked() or {}

    def destroy_specific_pack(self, *, reason: str = 'manual_destroy') -> dict[str, Any]:
        with self._lock:
            self._pack_watch_stop.set()
            if not self._specific_pack:
                return {'destroyed': False, 'desktop': self.snapshot()}
            if not self._specific_destroyed:
                if not SP.destroy_desktop_specific_pack(
                    self._specific_pack.get('packDir') or '',
                    expected_code=str(self._specific_pack.get('sessionCode') or ''),
                ):
                    return dict(destroyed=False,reason='not_owned_or_changed',desktop=self.snapshot())
                self._specific_pack['answerKey'] = {}
                self._specific_destroyed = True
                self._specific_destroyed_reason = reason
                self._specific_destroyed_at = time.strftime('%H:%M:%S')
            return {'destroyed': True, 'reason': self._specific_destroyed_reason, 'desktop': self.snapshot()}

    def stop(self) -> None:
        """Stop folder watcher and cleanly self-destruct any leftover Desktop Black Hole pack on exit."""
        with self._lock:
            self._pack_watch_stop.set()
            if self._specific_pack and not self._specific_destroyed and not self._specific_grades:
                if not SP.destroy_desktop_specific_pack(
                    self._specific_pack.get('packDir') or '',
                    expected_code=str(self._specific_pack.get('sessionCode') or ''),
                ):
                    return
                self._specific_pack['answerKey'] = {}
                self._specific_destroyed = True
                self._specific_destroyed_reason = 'app_shutdown'
                self._specific_destroyed_at = time.strftime('%H:%M:%S')

    def grade_specific_reply(
        self,
        *,
        kind: str,
        text: str,
        claimed_model: str = '',
    ) -> dict[str, Any]:
        with self._lock:
            if not self._specific_pack:
                raise ValueError('请先生成微媒体测试包后再提交判卷')
            self._sync_pack_presence_locked()
            if self._specific_destroyed:
                raise ValueError('当前黑洞测试包已销毁或已从桌面删除，请重新生成测试包')
            if not SP.owned_pack(self._specific_pack):
                raise ValueError('媒体包文件已变化，保留原件，请重新生成')
            ans_map = self._specific_pack.get('answerKey') or {}
            canary_code = str((ans_map.get('c5_canary') or {}).get('canary') or '')
            eff_model = claimed_model or self._specific_pack.get('claimedModel') or ''
            submissions = SP.parse_desktop_specific_submission(
                kind=kind,
                reply_text=text,
                available_kinds=set(ans_map.keys()),
                canary_code=canary_code,
                claimed_model=eff_model,
            )
            graded_items: list[dict[str, Any]] = []
            for mk, norm_text, explicit_unsupported in submissions:
                ans_key = ans_map.get(mk)
                if ans_key is None:
                    raise ValueError(f'测试包中不包含探针项：{mk}')
                g = SP.grade_desktop_specific_reply(
                    kind=mk,
                    reply_text=norm_text,
                    expected=ans_key,
                    claimed_model=eff_model,
                    explicit_unsupported=explicit_unsupported,
                )
                if eff_model==self._specific_pack.get('claimedModel'):
                    self._specific_grades[mk] = g
                else:
                    g.update(exploratory=True,canSaveTrustedBaseline=False)
                graded_items.append(g)

            # Auto-destroy Desktop Black Hole pack once all generated media probes are graded
            # AND at least one probe produced an effective model evaluation (not 100% client-unsupported).
            req_ids = {f['id'] for f in (self._specific_pack.get('files') or []) if f.get('id')}
            all_req_graded = bool(req_ids and req_ids <= set(self._specific_grades.keys()))
            has_effective_model_grade = any(
                (self._specific_grades.get(fid) or {}).get('status') != 'unsupported_by_client'
                for fid in req_ids
            )
            all_client_unsupported = all_req_graded and not has_effective_model_grade
            auto_destroyed = False
            if all_req_graded and has_effective_model_grade:
                self._pack_watch_stop.set()
                if SP.destroy_desktop_specific_pack(
                    self._specific_pack.get('packDir') or '',
                    expected_code=str(self._specific_pack.get('sessionCode') or ''),
                ):
                    self._specific_pack['answerKey'] = {}
                    self._specific_destroyed = True
                    self._specific_destroyed_reason = 'graded_complete'
                    self._specific_destroyed_at = time.strftime('%H:%M:%S')
                    auto_destroyed = True
            return {
                'grade': graded_items[-1],
                'gradedItems': graded_items,
                'gradedBatchCount': len(graded_items),
                'grades': dict(self._specific_grades),
                'autoDestroyed': auto_destroyed,
                'allClientUnsupported': all_client_unsupported,
                'desktop': self.snapshot(),
            }

    def _score_locked(self, *, simulated: bool) -> dict[str, Any]:
        s = self._session
        run = self.identifier.score_observed_cells(
            s['observedCells'],
            claimed_model=s['claimedModel'],
            source_mode='desktop',
            target=f'desktop:{s["client"]}',
            profile_key=s['profile'],
            simulated=simulated, source=s['source'],session_code=s['sessionCode'],
            note=f'桌面端回采模式（{s["client"]} · 累计 {s["roundsHarvested"]} 轮 / {s["totalSamples"]} 条行为样本）。',
            record=True,
        )
        s['lastResult'] = run
        return run
