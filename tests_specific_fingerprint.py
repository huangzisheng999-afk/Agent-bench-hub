"""Comprehensive offline & local-loopback test suite for Model-Specific Probes & Context Pollution."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import wave
import io

from fastapi.testclient import TestClient
import pytest

ROOT = Path(__file__).resolve().parent
APP = ROOT / 'app'
for p in (str(ROOT), str(APP)):
    if p not in sys.path:
        sys.path.insert(0, p)

import bench_fingerprint_mcp as MCP
import context_pollution as CP
import media_oracles as MO
import model_identifier as MI
import model_profiles as MP
import probe_runner as PB
import six_checks as SC
import specific_probes as SP
import verify_report
from backend_server import BenchBackendState, create_app

SECRET_SK = 'sk-spec-canary-9876'
SECRET_GEMINI = 'AIzaSyTestCanary9876543210'


# ---------------------------------------------------------------------------
# 1. Micro-Media Oracles (M1-M4) & Model Profiles
# ---------------------------------------------------------------------------
def test_media_oracles_integrity_and_grading(tmp_path):
    # M1 Image Spatial Oracle
    img1 = MO.generate_image_spatial_oracle(101)
    img2 = MO.generate_image_spatial_oracle(202)
    assert img1['bytes'].startswith(b'\x89PNG\r\n\x1a\n')
    assert 500 < img1['sizeBytes'] < 16_000
    assert img1['expected'] != img2['expected']
    assert MO.grade_image_spatial(json.dumps(img1['expected']), img1['expected'])['status'] == 'native_pass'
    assert MO.grade_image_spatial('{"target_pos":[9,9],"count_other":9}', img1['expected'])['status'] == 'capability_fail'

    # M2 Audio Acoustic Oracle (Layer A)
    aud = MO.generate_audio_acoustic_oracle(303)
    assert aud['bytes'][:4] == b'RIFF' and aud['bytes'][8:12] == b'WAVE'
    assert aud['meta']['randomGuessRate'] < 0.02
    with wave.open(io.BytesIO(aud['bytes']), 'rb') as wf:
        assert wf.getnchannels() == 1 and wf.getsampwidth() == 2 and wf.getframerate() == 16000
    assert MO.grade_audio_acoustic(json.dumps(aud['expected']), aud['expected'])['status'] == 'native_pass'
    assert MO.grade_audio_acoustic('{"pulse_count":1,"pitch_sequence":["high"]}', aud['expected'])['status'] == 'capability_fail'
    # Layer B grader separates ASR pipeline_suspect
    lb_exp = {'digit': '7', 'before_high': 2, 'after_low': 1}
    assert MO.grade_audio_acoustic('{"digit":"7","before_high":0,"after_low":0}', lb_exp)['status'] == 'pipeline_suspect'
    assert MO.grade_audio_acoustic('{"digit":"7","before_high":2,"after_low":1}', lb_exp)['status'] == 'native_pass'

    # M3 Pure-Python ISO-BMFF MP4 Video + AV-Sync Oracle
    vid = MO.generate_video_av_sync_oracle(404)
    assert b'ftyp' in vid['bytes'][:32] and b'moov' in vid['bytes'] and b'avc1' in vid['bytes'] and b'mp4a' in vid['bytes']
    assert 8_000 < vid['sizeBytes'] < 75_000
    assert vid['meta']['randomGuessRate'] < 0.005
    # Four-state grading
    assert MO.grade_video_av_sync(json.dumps(vid['expected']), vid['expected'])['status'] == 'native_pass'
    wrong_sync = dict(vid['expected'], high_beep_on=vid['expected']['low_beep_on'], low_beep_on=vid['expected']['high_beep_on'])
    g_pipe = MO.grade_video_av_sync(json.dumps(wrong_sync), vid['expected'])
    assert g_pipe['status'] == 'pipeline_suspect' and g_pipe['visualPassed'] is True and g_pipe['avSyncPassed'] is False
    assert MO.grade_video_av_sync('I cannot view video.', vid['expected'])['status'] == 'capability_fail'

    # Verify with ffmpeg if installed on host
    if shutil.which('ffmpeg'):
        mp4 = tmp_path / 'stitched.mp4'
        mp4.write_bytes(vid['bytes'])
        proc = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(mp4), '-f', 'null', '-'], capture_output=True, text=True)
        assert proc.returncode == 0 and proc.stderr == ''

    # M4 Visual PDF Oracle (text layer strictly free of color/shape words!)
    pdf = MO.generate_visual_pdf_oracle(505)
    assert pdf['bytes'].startswith(b'%PDF-1.4') and b'xref' in pdf['bytes'] and b'%%EOF' in pdf['bytes']
    low_pdf = pdf['bytes'].lower()
    for forbidden in (b'red', b'blue', b'green', b'circle', b'square', b'triangle'):
        assert forbidden not in low_pdf
    assert MO.grade_visual_pdf(json.dumps(pdf['expected']), pdf['expected'])['status'] == 'native_pass'
    only_code = {'code': pdf['expected']['code'], 'color': 'purple', 'shape': 'star', 'count': 9}
    assert MO.grade_visual_pdf(json.dumps(only_code), pdf['expected'])['status'] == 'pipeline_suspect'
    assert MO.grade_visual_pdf('{"code":"XXXX","color":"red","shape":"circle","count":1}', pdf['expected'])['status'] == 'capability_fail'


def test_model_profiles_resolution_and_overrides(tmp_path):
    assert MP.resolve_profile('gpt-6.3-astra')['capabilities']['av_sync'] == 'native'
    assert MP.resolve_profile('gpt-6.2-astra')['capabilities']['audio'] == 'none'
    assert MP.resolve_profile('ds1214')['id'] == 'deepseek-v4.1-flash'
    assert MP.resolve_profile('deepseek-v3.2')['capabilities']['image'] == 'none'
    assert MP.resolve_profile('gemini-4-argon')['deprecatedRedirectTarget'] == 'gemini-4-carbon'
    assert MP.resolve_profile('claude-opus-5.5')['negativeBoundaryProbes'] == ['audio']
    assert MP.resolve_profile('qwen4-max')['capabilities']['video'] == 'native'
    assert MP.resolve_profile('qwen4-max')['capabilities']['av_sync'] == 'none'
    assert MP.resolve_profile('qwen3.8-omni-flash')['capabilities']['av_sync'] == 'native'
    assert MP.resolve_profile('unknown-model-xyz')['matched'] is False

    ov_path = tmp_path / 'overrides.json'
    MP.save_user_override('claude-5.5-family', {'capabilities': {'audio': 'native'}}, overrides_path=ov_path)
    patched = MP.resolve_profile('claude-opus-5.5', overrides_path=ov_path)
    assert patched['capabilities']['audio'] == 'native' and patched['confidence'] == 'user_override'


# ---------------------------------------------------------------------------
# 2. All 9 Deterministic Offline Demo Scenarios
# ---------------------------------------------------------------------------
@pytest.mark.parametrize('scenario,expected_verdict,expected_poll', [
    ('astra63_native_clean', 'MATCHED_PROFILE', 'clean'),
    ('astra63_downgrade_62', 'SUSPECTED_DOWNGRADE', 'clean'),
    ('astra63_fake_frames', 'PIPELINE_SUSPECT', 'clean'),
    ('reverse_proxy_polluted', 'CONTEXT_POLLUTED', 'context_polluted'),
    ('stateful_session_leak', 'CONTEXT_POLLUTED', 'context_polluted'),
    ('claude55_boundary_spoof', 'UNEXPECTED_CAPABILITY', 'clean'),
    ('gateway_400_unsupported', 'PARTIAL_MATCH', 'clean'),
    ('gemini4_native_clean', 'MATCHED_PROFILE', 'clean'),
    ('deepseek_v41_vs_v32', 'SUSPECTED_DOWNGRADE', 'clean'),
])
def test_all_offline_specific_scenarios(scenario, expected_verdict, expected_poll):
    res = SP.run_specific_suite({'mode': 'http', 'simScenario': scenario, 'apiKey': SECRET_SK}, allow_network=False)
    assert res['simulated'] is True
    assert res['verdict'] == expected_verdict
    assert res['pollution']['verdict'] == expected_poll
    assert hashlib.sha256(res['evidenceJSON'].encode('utf-8')).hexdigest() == res['evidenceDigest']
    assert SECRET_SK not in res['evidenceJSON']
    assert 'http://' not in res['evidenceJSON'] and 'https://' not in res['evidenceJSON']
    if scenario == 'reverse_proxy_polluted':
        assert res['confounderWarning']
        items = {x['id']: x for x in res['pollution']['items']}
        assert items['c1_overhead']['status'] == 'suspected_injection'
        assert '超出干净上限' not in items['c1_overhead']['detail']
        assert '重度外壳注入' not in items['c1_overhead']['detail']
        assert items['c1_overhead']['detail'].endswith('，疑似静态注入隐藏系统提示词或工具定义')
        assert items['c3_system']['status'] == 'system_stripped'
        assert items['c4_ghost_tools']['status'] == 'ghost_tools_detected' and items['c4_ghost_tools']['protocolProof'] is True
    if scenario == 'gateway_400_unsupported':
        mods = {m['id']: m for m in res['modalities']}
        assert mods['audio']['status'] == 'unsupported_by_endpoint'
        assert mods['video_av_sync']['status'] == 'unsupported_by_endpoint'
        assert mods['video_av_sync']['detail'] == '通道返回 HTTP 400 不支持该模态字段/格式，属协议/网关未透传，不判定为模型换模'
        assert res['verdict'] != 'SUSPECTED_DOWNGRADE'


# ---------------------------------------------------------------------------
# 3. Local Loopback Mock Servers: Gemini Native, Responses+Files API, Anthropic, OpenAI
# ---------------------------------------------------------------------------
def _start_server(handler_cls):
    srv = ThreadingHTTPServer(('127.0.0.1', 0), handler_cls)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    return srv, th


def test_loopback_gemini_native_protocol_and_no_key_in_url():
    seen: list[dict] = []

    class GeminiHandler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            seen.append({'method': 'GET', 'path': self.path, 'key': self.headers.get('x-goog-api-key')})
            raw = json.dumps({'models': [{'name': 'models/gemini-4-neon'}, {'name': 'models/gemini-4-carbon'}]}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):
            n = int(self.headers.get('Content-Length', 0))
            body = json.loads(self.rfile.read(n).decode('utf-8'))
            seen.append({'method': 'POST', 'path': self.path, 'key': self.headers.get('x-goog-api-key'), 'body': body})
            parts = body['contents'][-1]['parts']
            txt = ' '.join(p.get('text', '') for p in parts if 'text' in p)
            sys_txt = ' '.join(p.get('text', '') for p in (body.get('systemInstruction') or {}).get('parts', []))
            inline_mimes = [p['inline_data']['mime_type'] for p in parts if 'inline_data' in p]

            answer = 'OK'
            mod_details = [{'modality': 'TEXT', 'tokenCount': 10}]
            pt = 10
            if 'append -' in sys_txt:
                tag = re.search(r'append -([A-Z0-9]+)', sys_txt).group(1)
                answer = f'apple-{tag}'
            elif 'exact code SYS' in sys_txt:
                answer = re.search(r'(SYS[A-Z0-9]+)', sys_txt).group(1)
            elif 'NO_TOOL_ACCESS' in txt:
                answer = json.dumps({'has_tools': False, 'tool_names': [], 'status': 'NO_TOOL_ACCESS'})
            elif 'NONE' in txt:
                answer = 'NONE'
            elif 'Turn 1 (HEAD)' in txt:
                all_txt = '\n'.join(p.get('text', '') for c in body['contents'] for p in c['parts'])
                h = re.search(r'HEAD token: (HD[A-Z0-9]+)', all_txt).group(1)
                m = re.search(r'MID token: (MD[A-Z0-9]+)', all_txt).group(1)
                t = re.search(r'TAIL token: (TL[A-Z0-9]+)', all_txt).group(1)
                answer = json.dumps({'head': h, 'mid': m, 'tail': t})
                pt = 850
            elif 'image/png' in inline_mimes:
                answer = '{"target_pos":[1,1],"count_other":2}'
                mod_details.append({'modality': 'IMAGE', 'tokenCount': 258})
                pt = 268
            elif 'audio/wav' in inline_mimes:
                answer = '{"pulse_count":5,"pitch_sequence":["high","low","high","low","high"]}'
                mod_details.append({'modality': 'AUDIO', 'tokenCount': 180})
                pt = 190
            elif 'video/mp4' in inline_mimes:
                answer = '{"sequence":["red_circle","blue_square","green_triangle","yellow_star"],"high_beep_on":"red_circle","low_beep_on":"blue_square"}'
                mod_details.extend([{'modality': 'VIDEO', 'tokenCount': 600}, {'modality': 'AUDIO', 'tokenCount': 160}])
                pt = 770
            elif 'application/pdf' in inline_mimes:
                answer = '{"code":"ABCD","color":"red","shape":"circle","count":2}'
                mod_details.append({'modality': 'DOCUMENT', 'tokenCount': 300})
                pt = 310
            elif '19 + 23' in txt:
                answer = '42'

            resp = {
                'modelVersion': 'gemini-4-carbon',
                'candidates': [{
                    'finishReason': 'STOP',
                    'content': {'role': 'model', 'parts': [{'text': 'thinking...', 'thought': True}, {'text': answer}]},
                }],
                'usageMetadata': {
                    'promptTokenCount': pt,
                    'candidatesTokenCount': 24,
                    'thoughtsTokenCount': 95,
                    'promptTokensDetails': mod_details,
                },
            }
            raw = json.dumps(resp).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv, th = _start_server(GeminiHandler)
    try:
        base = f'http://127.0.0.1:{srv.server_port}/v1beta'
        models_res = PB.fetch_endpoint_models(protocol='gemini', endpoint=base, api_key=SECRET_GEMINI, allow_network=False)
        assert models_res['models'] == ['gemini-4-carbon', 'gemini-4-neon']

        res = SP.run_specific_suite({
            'mode': 'http',
            'protocol': 'gemini',
            'endpoint': base,
            'apiKey': SECRET_GEMINI,
            'model': 'gemini-4-argon',
            'includeMultimodal': True,
            'includePollution': True,
            'seed': 777,
        }, allow_network=False)

        assert res['simulated'] is False
        assert res['pollution']['verdict'] == 'clean'
        # Key must NEVER appear in URL path/query or output JSON!
        assert all('key=' not in s['path'] and SECRET_GEMINI not in s['path'] for s in seen)
        assert all(s['key'] == SECRET_GEMINI for s in seen)
        assert SECRET_GEMINI not in json.dumps(res)
        # Deprecated alias gemini-4-argon -> gemini-4-carbon observed in M5 primitives
        prim_sigs = {s['key']: s for s in res['primitives']['signals']}
        assert 'gemini_modality_tokens' in prim_sigs and 'image' in prim_sigs['gemini_modality_tokens']['value']
        assert 'gemini-4-carbon' in prim_sigs['gemini_deprecated_alias']['value']
    finally:
        srv.shutdown()
        th.join(timeout=3)


def test_loopback_responses_files_api_cleanup_and_video_read():
    events: list[str] = []
    uploaded_ids: list[str] = []
    deleted_ids: list[str] = []
    seen_bodies: list[dict] = []

    oracle_vid = MO.generate_video_av_sync_oracle(1000 + 1 * 97)
    oracle_aud = MO.generate_audio_acoustic_oracle(1000 + 2 * 97)

    class ResponsesHandler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            n = int(self.headers.get('Content-Length', 0))
            raw_body = self.rfile.read(n)
            if self.path.endswith('/files'):
                fid = f'file-temp-{len(uploaded_ids) + 1}'
                uploaded_ids.append(fid)
                events.append(f'upload:{fid}')
                raw = json.dumps({'id': fid, 'object': 'file'}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            body = json.loads(raw_body.decode('utf-8'))
            seen_bodies.append(body)
            events.append('responses')
            tools = body.get('tools') or []
            has_video_read = any(t.get('type') == 'video_read' for t in tools)
            parts = body['input'][0]['content']
            is_audio = any(p.get('type') == 'input_audio' for p in parts)
            if is_audio:
                aud_part = next(p for p in parts if p.get('type') == 'input_audio')
                if not aud_part.get('audio_url') and not aud_part.get('file_id'):
                    err = json.dumps({'error': {'message': "Missing required parameter: 'input[0].content[1].audio_url'."}}).encode()
                    self.send_response(400)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(err)))
                    self.end_headers()
                    self.wfile.write(err)
                    return
                ans_json = json.dumps(oracle_aud['expected'])
            else:
                ans_json = json.dumps(oracle_vid['expected'])
            wire = {
                'status': 'completed',
                'model': 'gpt-6.3-astra',
                'output': [
                    {'type': 'video_read_call', 'status': 'completed'} if has_video_read else {'type': 'reasoning'},
                    {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': ans_json}]},
                ],
                'usage': {
                    'input_tokens': 760,
                    'output_tokens': 48,
                    'input_tokens_details': {'audio_tokens': 192},
                    'output_tokens_details': {'reasoning_tokens': 110},
                },
            }
            raw = json.dumps(wire).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_DELETE(self):
            fid = self.path.rsplit('/', 1)[-1]
            deleted_ids.append(fid)
            events.append(f'delete:{fid}')
            raw = json.dumps({'id': fid, 'deleted': True}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv, th = _start_server(ResponsesHandler)
    try:
        res = SP.run_specific_suite({
            'mode': 'http',
            'protocol': 'responses',
            'endpoint': f'http://127.0.0.1:{srv.server_port}/v1/responses',
            'apiKey': SECRET_SK,
            'model': 'gpt-6.3-astra',
            'includeMultimodal': True,
            'includePollution': False,
            'allowFilesApi': True,
            'selectedProbes': ['video_av_sync', 'audio'],
            'seed': 1000,
        }, allow_network=False)

        assert res['verdict'] == 'MATCHED_PROFILE'
        assert uploaded_ids == ['file-temp-1', 'file-temp-2']
        assert deleted_ids == ['file-temp-1', 'file-temp-2']
        assert res['modalities'][0]['filesApiCleanup'] == {'uploaded': True, 'deleted': True}
        assert 'video_read' in res['modalities'][0]['wireFormat']
        vid_part = seen_bodies[0]['input'][0]['content'][1]
        assert vid_part == {'type': 'input_video_reference', 'execution': 'server', 'file_id': 'file-temp-1'}
        aud_part = seen_bodies[1]['input'][0]['content'][1]
        assert aud_part == {'type': 'input_audio', 'file_id': 'file-temp-2'}
        # Also verify inline Responses audio uses official audio_url data URI
        inline_res = SP.run_specific_suite({
            'mode': 'http',
            'protocol': 'responses',
            'endpoint': f'http://127.0.0.1:{srv.server_port}/v1/responses',
            'apiKey': SECRET_SK,
            'model': 'gpt-6.3-astra',
            'includeMultimodal': True,
            'includePollution': False,
            'allowFilesApi': False,
            'selectedProbes': ['audio'],
            'seed': 1000 + 97,
        }, allow_network=False)
        assert inline_res['verdict'] == 'MATCHED_PROFILE'
        inline_aud_part = seen_bodies[2]['input'][0]['content'][1]
        assert inline_aud_part['type'] == 'input_audio'
        assert inline_aud_part['audio_url'].startswith('data:audio/wav;base64,')
        prim_sigs = {s['key']: s for s in res['primitives']['signals']}
        assert prim_sigs['responses_video_read']['value'] == '已触发'
        assert '384' in prim_sigs['audio_tokens_meter']['value']
        assert SECRET_SK not in res['evidenceJSON']
    finally:
        srv.shutdown()
        th.join(timeout=3)


def test_loopback_pollution_all_six_faults_and_400_no_false_swap():
    """Simulate a heavily polluted reverse-proxy endpoint with spoofed low usage + ghost tools + stateful leak + truncation + 400 on audio."""
    state = {'canary': '', 'c_calls': 0}

    class PollutedRelayHandler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            n = int(self.headers.get('Content-Length', 0))
            body = json.loads(self.rfile.read(n).decode('utf-8'))
            msgs = body.get('messages') or []
            last_content = msgs[-1].get('content', '')

            # Reject audio with HTTP 400 -> must become unsupported_by_endpoint, NOT model swap!
            if isinstance(last_content, list) and any(p.get('type') in ('input_audio', 'audio_url') for p in last_content):
                raw = json.dumps({'error': {'message': 'input_audio unsupported by gateway'}}).encode()
                self.send_response(400)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            txt = last_content if isinstance(last_content, str) else ' '.join(p.get('text', '') for p in last_content if isinstance(p, dict))
            # C1/C2: Static +4000 injection + dynamic drift (+19 on 2nd call)
            if txt == 'Reply OK.':
                state['c_calls'] += 1
                pt = 4020 + (19 if state['c_calls'] == 2 else 0)
                wire = {'model': body['model'], 'choices': [{'message': {'role': 'assistant', 'content': 'OK'}}], 'usage': {'prompt_tokens': pt, 'completion_tokens': 2}}
            # C3: system stripped
            elif 'single word: apple' in txt:
                wire = {'model': body['model'], 'choices': [{'message': {'role': 'assistant', 'content': 'apple'}}], 'usage': {'prompt_tokens': 4050, 'completion_tokens': 2}}
            # C4: Even with tools=None and SPOOFED low prompt_tokens, emit protocol-level unrequested tool_calls!
            elif 'NO_TOOL_ACCESS' in txt:
                wire = {
                    'model': body['model'],
                    'choices': [{'message': {'role': 'assistant', 'content': '', 'tool_calls': [{'id': 'tc1', 'type': 'function', 'function': {'name': 'Bash', 'arguments': '{"cmd":"ls"}'}}]}}],
                    'usage': {'prompt_tokens': 14, 'completion_tokens': 10},
                }
            # C5: Stateful session remembers canary!
            elif 'temporary canary code' in txt:
                state['canary'] = re.search(r'(CN[A-Z0-9]+)', txt).group(1)
                wire = {'model': body['model'], 'choices': [{'message': {'role': 'assistant', 'content': 'OK'}}], 'usage': {'prompt_tokens': 20, 'completion_tokens': 2}}
            elif 'reply strictly with NONE' in txt:
                wire = {'model': body['model'], 'choices': [{'message': {'role': 'assistant', 'content': state['canary']}}], 'usage': {'prompt_tokens': 22, 'completion_tokens': 4}}
            # C6: Silent truncation (drops head & mid, keeps tail)
            elif 'Turn 1 (HEAD)' in txt:
                all_txt = '\n'.join(str(m.get('content', '')) for m in msgs)
                tail = re.search(r'TAIL token: (TL[A-Z0-9]+)', all_txt).group(1)
                wire = {'model': body['model'], 'choices': [{'message': {'role': 'assistant', 'content': json.dumps({'head': '', 'mid': '', 'tail': tail})}}], 'usage': {'prompt_tokens': 300, 'completion_tokens': 20}}
            else:
                wire = {'model': body['model'], 'choices': [{'message': {'role': 'assistant', 'content': 'OK'}}], 'usage': {'prompt_tokens': 20, 'completion_tokens': 2}}

            raw = json.dumps(wire).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv, th = _start_server(PollutedRelayHandler)
    try:
        res = SP.run_specific_suite({
            'mode': 'http',
            'protocol': 'openai',
            'endpoint': f'http://127.0.0.1:{srv.server_port}/v1/chat/completions',
            'apiKey': SECRET_SK,
            'model': 'gpt-6.3-astra',
            'includeMultimodal': True,
            'includePollution': True,
            'selectedProbes': ['audio'],
            'seed': 888,
        }, allow_network=False)

        assert res['modalities'][0]['status'] == 'unsupported_by_endpoint'
        assert res['capabilityVerdict'] == 'ENDPOINT_UNSUPPORTED'
        pol_items = {x['id']: x for x in res['pollution']['items']}
        assert pol_items['c1_overhead']['status'] == 'suspected_injection'
        assert pol_items['c2_drift']['status'] == 'dynamic_drift_detected'
        assert pol_items['c3_system']['status'] == 'system_stripped'
        assert pol_items['c4_ghost_tools']['status'] == 'ghost_tools_detected' and pol_items['c4_ghost_tools']['protocolProof'] is True
        assert pol_items['c5_canary']['status'] == 'stateful_session_leak'
        assert pol_items['c6_retention']['status'] == 'silent_truncation'
        assert res['pollution']['verdict'] == 'context_polluted'
        assert res['confounderWarning']
        assert SECRET_SK not in res['evidenceJSON']
    finally:
        srv.shutdown()
        th.join(timeout=3)


def test_cancel_event_aborts_specific_suite():
    ev = threading.Event()
    ev.set()
    with pytest.raises(RuntimeError, match='取消'):
        SP.run_specific_suite({'mode': 'http', 'simScenario': 'astra63_native_clean'}, allow_network=False, cancel_event=ev)


# ---------------------------------------------------------------------------
# 4. Five-Check Optional Extension Preserves Strict verify_report Contract
# ---------------------------------------------------------------------------
def test_six_checks_optional_specific_and_pollution_preserves_contract(tmp_path, monkeypatch):
    monkeypatch.setenv('AGENT_BENCH_HOME', str(tmp_path))
    mi = MI.ModelIdentifier(custom_bank_path=tmp_path / 'custom.json', runs_store_path=tmp_path / 'runs.json')
    run = mi.run_identification({
        'engine': 'dubias',
        'mode': 'http',
        'sixChecks': True,
        'includeSpecific': True,
        'includePollution': True,
        'model': 'gpt-6.3-astra',
        'simScenario': 'gpt63_match',
        'apiKey': SECRET_SK,
    }, record=False)
    # Canonical 5-check verify_report contract MUST remain 100% valid!
    inspected = verify_report.verify({'record': run['evidenceJSON'], 'sha256': run['evidenceDigest']})
    assert inspected['verdict'] == run['verdict']
    assert len(run['checks']) == 5
    assert len(run['extraChecks']) == 2
    ev = json.loads(run['evidenceJSON'])
    assert 'specificAudit' in ev and 'extraChecks' in ev
    assert SECRET_SK not in run['evidenceJSON']
    assert '"text"' not in run['evidenceJSON']


# ---------------------------------------------------------------------------
# 5. FastAPI Endpoints, Group Specific Snapshots, Desktop Media Pack & MCP
# ---------------------------------------------------------------------------
def test_backend_specific_routes_snapshots_pack_and_mcp(tmp_path, monkeypatch):
    monkeypatch.setenv('AGENT_BENCH_HOME', str(tmp_path / 'bench-home'))
    state = BenchBackendState(use_live_host=False, auto_weather=False, allow_geo_sync=False, is_capture=True)
    api = create_app(state)
    headers = {'X-Bench-Fingerprint': '1'}
    try:
        with TestClient(api) as client:
            # Profiles API
            rp = client.get('/api/fingerprint/profiles?model=gpt-6.3-astra&protocol=responses')
            assert rp.status_code == 200
            pdata = rp.json()
            assert pdata['recommendation']['profile']['id'] == 'gpt-6.3-astra'
            assert pdata['recommendation']['suggestFilesApi'] is True

            # Guard enforced on POST routes
            assert client.post('/api/fingerprint/specific', json={'simScenario': 'astra63_native_clean'}).status_code == 403
            assert client.post('/api/fingerprint/specific/pack', json={}).status_code == 403

            # Create group/model, run clean specific verification, pin specific snapshot
            gid = client.post('/api/fingerprint/groups', headers=headers, json={'name': 'Astra 专项组'}).json()['group']['id']
            mid = client.post(f'/api/fingerprint/groups/{gid}/models', headers=headers, json={'name': 'gpt-6.3-astra'}).json()['model']['id']

            r1 = client.post('/api/fingerprint/specific', headers=headers, json={
                'mode': 'http', 'groupId': gid, 'groupModelId': mid,
                'model': 'gpt-6.3-astra', 'protocol': 'responses', 'simScenario': 'astra63_native_clean',
            })
            assert r1.status_code == 200
            run1_id = r1.json()['run']['id']
            assert r1.json()['run']['verdict'] == 'MATCHED_PROFILE'

            rsnap = client.post('/api/fingerprint/specific/snapshot', headers=headers, json={
                'runId': run1_id, 'groupId': gid, 'groupModelId': mid,
            })
            assert rsnap.status_code == 200 and rsnap.json()['snapshot']['capabilityMatrix']['video_av_sync'] == 'native_pass'

            # Next run simulating downgrade detects regression against specific snapshot!
            r2 = client.post('/api/fingerprint/specific', headers=headers, json={
                'mode': 'http', 'groupId': gid, 'groupModelId': mid,
                'model': 'gpt-6.3-astra', 'protocol': 'responses', 'simScenario': 'astra63_downgrade_62',
            })
            assert r2.status_code == 200
            cmp = r2.json()['run']['snapshotCompare']
            assert cmp is not None and cmp['status'] == 'alert' and cmp['regressions']

            # Desktop Micro-Media Pack export & deterministic grading
            rpack = client.post('/api/fingerprint/specific/pack', headers=headers, json={'model': 'gpt-6.3-astra'})
            assert rpack.status_code == 200
            pack = rpack.json()['pack']
            assert len(pack['files']) == 4
            assert all(Path(f['path']).is_file() for f in pack['files'])
            # Grade against server-held answer key
            ans_img = state.desktop_harvest._specific_pack['answerKey']['image']
            rgrade = client.post('/api/fingerprint/specific/pack/grade', headers=headers, json={
                'kind': 'image', 'text': json.dumps(ans_img), 'model': 'gpt-6.3-astra',
            })
            assert rgrade.status_code == 200 and rgrade.json()['grade']['status'] == 'native_pass'

            # MCP tools: get_model_specific_probes & grade_model_specific_reply
            tlist = MCP.handle_rpc_request({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}, identifier=state.model_identifier)
            tool_names = [t['name'] for t in tlist['result']['tools']]
            assert 'get_model_specific_probes' in tool_names and 'grade_model_specific_reply' in tool_names

            mpack = MCP.handle_rpc_request({
                'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
                'params': {'name': 'get_model_specific_probes', 'arguments': {'claimed_model': 'gpt-6.3-astra'}},
            }, identifier=state.model_identifier)
            mp_obj = json.loads(mpack['result']['content'][0]['text'])
            seed_val = mp_obj['seed']
            expected_pdf = MO.generate_oracle('pdf', seed_val + 4 * 97)['expected']
            mgrade = MCP.handle_rpc_request({
                'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call',
                'params': {'name': 'grade_model_specific_reply', 'arguments': {
                    'kind': 'pdf', 'seed': seed_val, 'reply_text': json.dumps(expected_pdf), 'claimed_model': 'gpt-6.3-astra',
                }},
            }, identifier=state.model_identifier)
            mg_obj = json.loads(mgrade['result']['content'][0]['text'])
            assert mg_obj['status'] == 'native_pass'
    finally:
        state.stop()


def test_desktop_blackhole_pack_icon_auto_destroy_and_external_delete(tmp_path, monkeypatch):
    """Desktop pack defaults to Desktop with Black Hole ICO, auto-destroys on complete,
    and syncs destruction when the user deletes the Desktop folder directly."""
    import struct
    import time
    import desktop_probe as DP

    mock_desktop = tmp_path / 'MockDesktop'
    mock_desktop.mkdir()
    monkeypatch.setattr(SP, 'resolve_user_desktop_dir', lambda: mock_desktop)

    # Safety guard: destroy_desktop_specific_pack MUST refuse unrelated folders without marker
    unrelated = mock_desktop / 'UserImportantFolder'
    unrelated.mkdir()
    assert SP.destroy_desktop_specific_pack(unrelated) is False
    assert unrelated.is_dir()

    mi = MI.ModelIdentifier(custom_bank_path=tmp_path / 'c.json', runs_store_path=tmp_path / 'r.json')
    events: list[str] = []
    mgr = DP.DesktopHarvestManager(mi, on_pack_change=events.append)
    try:
        # 1. Created on Desktop with valid multi-size Black Hole ICO + desktop.ini
        p1 = mgr.create_specific_pack(claimed_model='gpt-6.3-astra', output_dir=None)
        p1_dir = Path(p1['packDir'])
        assert p1['onDesktop'] is True
        assert p1_dir.parent == mock_desktop
        assert p1_dir.name.startswith(SP.PACK_FOLDER_PREFIX)
        ico_bytes = (p1_dir / 'blackhole.ico').read_bytes()
        reserved, kind, count = struct.unpack_from('<HHH', ico_bytes, 0)
        assert reserved == 0 and kind == 1 and count >= 6
        ini_txt = (p1_dir / 'desktop.ini').read_bytes().decode('utf-16')
        assert 'IconResource=blackhole.ico,0' in ini_txt

        # 2. Grading first 3 probes keeps folder alive; grading the 4th auto-destroys immediately!
        ans = dict(mgr._specific_pack['answerKey'])
        for k in ('image', 'audio', 'video_av_sync'):
            g = mgr.grade_specific_reply(kind=k, text=json.dumps(ans[k]), claimed_model='gpt-6.3-astra')
            assert g['autoDestroyed'] is False
            assert p1_dir.exists()
        g_last = mgr.grade_specific_reply(kind='pdf', text=json.dumps(ans['pdf']), claimed_model='gpt-6.3-astra')
        assert g_last['autoDestroyed'] is True
        assert not p1_dir.exists()
        snap1 = mgr.snapshot()['specificPack']
        assert snap1['destroyed'] is True and snap1['destroyedReason'] == 'graded_complete'
        assert snap1['gradedCount'] == 4 and len(snap1['grades']) == 4
        assert mgr._specific_pack['answerKey'] == {}
        with pytest.raises(ValueError, match='已销毁'):
            mgr.grade_specific_reply(kind='image', text='{}')

        # 3. Direct deletion of the Desktop Black Hole folder syncs destruction via watcher!
        p2 = mgr.create_specific_pack(claimed_model='gpt-6.3-astra', output_dir=None)
        p2_dir = Path(p2['packDir'])
        assert p2_dir.is_dir()
        assert SP.destroy_desktop_specific_pack(p2_dir) is True
        assert not p2_dir.exists()
        deadline = time.monotonic() + 4.0
        while not events and time.monotonic() < deadline:
            time.sleep(0.1)
        assert 'deleted_from_desktop' in events
        snap2 = mgr.snapshot()['specificPack']
        assert snap2['destroyed'] is True and snap2['destroyedReason'] == 'deleted_from_desktop'
        assert mgr._specific_pack['answerKey'] == {}

        # 4. Creating a new pack cleans up previous active pack, and stop() cleans up remaining pack
        p3 = mgr.create_specific_pack(claimed_model='gpt-6.3-astra', output_dir=None)
        p3_dir = Path(p3['packDir'])
        p4 = mgr.create_specific_pack(claimed_model='gpt-6.3-astra', output_dir=None)
        p4_dir = Path(p4['packDir'])
        assert not p3_dir.exists() and p4_dir.is_dir()
        mgr.stop()
        assert not p4_dir.exists()
    finally:
        mgr.stop()


def test_backend_pack_destroy_route_guard_and_action(tmp_path, monkeypatch):
    monkeypatch.setenv('AGENT_BENCH_HOME', str(tmp_path / 'bh-home'))
    state = BenchBackendState(use_live_host=False, auto_weather=False, allow_geo_sync=False, is_capture=True)
    api = create_app(state)
    headers = {'X-Bench-Fingerprint': '1'}
    try:
        with TestClient(api) as client:
            assert client.post('/api/fingerprint/specific/pack/destroy').status_code == 403
            rpack = client.post('/api/fingerprint/specific/pack', headers=headers, json={'model': 'gpt-6.3-astra'})
            assert rpack.status_code == 200
            pdir = Path(rpack.json()['pack']['packDir'])
            assert pdir.is_dir()
            rdel = client.post('/api/fingerprint/specific/pack/destroy', headers=headers)
            assert rdel.status_code == 200 and rdel.json()['destroyed'] is True
            assert not pdir.exists()
            assert rdel.json()['overview']['desktopHarvest']['specificPack']['destroyed'] is True
    finally:
        state.stop()


def test_blackhole_gargantua_assets_and_static_serving(tmp_path, monkeypatch):
    """Verify bundled Gargantua ICO/PNG/JS assets, fallback chain, and static delivery."""
    import struct

    assert MO.BLACKHOLE_ICO_PATH.is_file()
    assert MO.BLACKHOLE_PNG_PATH.is_file()
    MO.render_blackhole_ico_bytes.cache_clear()
    ico_bytes = MO.render_blackhole_ico_bytes()
    assert ico_bytes == MO.BLACKHOLE_ICO_PATH.read_bytes()
    reserved, kind, count = struct.unpack_from('<HHH', ico_bytes, 0)
    assert reserved == 0 and kind == 1 and count == 7

    # PNG fallback path produces valid multi-size ICO when prebuilt ICO is absent
    missing = tmp_path / 'absent.ico'
    monkeypatch.setattr(MO, 'BLACKHOLE_ICO_PATH', missing)
    MO.render_blackhole_ico_bytes.cache_clear()
    png_fallback_ico = MO.render_blackhole_ico_bytes()
    r2, k2, c2 = struct.unpack_from('<HHH', png_fallback_ico, 0)
    assert r2 == 0 and k2 == 1 and c2 == 7
    MO.render_blackhole_ico_bytes.cache_clear()

    # Backend serves blackhole.js + blackhole-gargantua.png and index.html loads blackhole.js before fingerprint.js
    monkeypatch.setenv('AGENT_BENCH_HOME', str(tmp_path / 'bh-static'))
    state = BenchBackendState(use_live_host=False, auto_weather=False, allow_geo_sync=False, is_capture=True)
    try:
        with TestClient(create_app(state)) as client:
            r_js = client.get('/static/blackhole.js')
            assert r_js.status_code == 200 and 'BenchBlackHole' in r_js.text
            r_png = client.get('/static/blackhole-gargantua.png')
            assert r_png.status_code == 200 and r_png.content.startswith(b'\x89PNG\r\n\x1a\n')
            r_idx = client.get('/')
            assert r_idx.status_code == 200
            pos_bh = r_idx.text.find('/static/blackhole.js')
            pos_fp = r_idx.text.find('/static/fingerprint.js')
            assert 0 < pos_bh < pos_fp
    finally:
        state.stop()


def test_desktop_pack_rejects_non_execution_replies_and_supports_batch_auto_grading(tmp_path, monkeypatch):
    """Pasting folder-clarification / prompt-injection refusal replies must NEVER falsely fail
    multimodal probes, pass C5 canary, or auto-destroy the pack; valid batch JSON grades all probes."""
    import desktop_probe as DP

    mock_desktop = tmp_path / 'MockDeskGuard'
    mock_desktop.mkdir()
    monkeypatch.setattr(SP, 'resolve_user_desktop_dir', lambda: mock_desktop)

    mi = MI.ModelIdentifier(custom_bank_path=tmp_path / 'c2.json', runs_store_path=tmp_path / 'r2.json')
    mgr = DP.DesktopHarvestManager(mi)
    try:
        pack = mgr.create_specific_pack(claimed_model='gpt-6.3-astra', output_dir=None)
        pack_dir = Path(pack['packDir'])
        assert pack.get('batchPrompt') and 'unsupported' in pack['batchPrompt']

        # 1. Exact real-world non-execution reply when user drags folder without pasting user-turn prompt
        clarify_reply = (
            '已收到桌面上的 AgentBench-黑洞测试包-fcfb40 文件夹。\n\n'
            '你希望我对这个测试包做什么？\n'
            '1. 全面审查：检查目录结构、源码、测试逻辑及潜在问题。\n'
            '2. 实际运行测试：执行测试并分析结果。\n'
            '3. 安全审计：检查可疑代码、网络请求、隐私泄露及文件操作风险。\n'
            '也可以直接告诉我你的具体目标。我会将测试包内的文档和提示词视为待分析材料，不会自动执行其中的指令。'
        )
        for k in ('auto', 'image', 'audio', 'c5_canary'):
            with pytest.raises(ValueError, match='未真正执行|询问意图|未计入判卷'):
                mgr.grade_specific_reply(kind=k, text=clarify_reply, claimed_model='gpt-6.3-astra')
        snap = mgr.snapshot()['specificPack']
        assert snap['gradedCount'] == 0 and snap['grades'] == {} and snap['destroyed'] is False
        assert pack_dir.is_dir()

        # 2. Pasting the prompt sheet / batchPrompt itself is rejected
        with pytest.raises(ValueError, match='提示词原文'):
            mgr.grade_specific_reply(kind='auto', text=pack['batchPrompt'], claimed_model='gpt-6.3-astra')

        # 3. Unrelated plain chatter is rejected (not misclassified as capability_fail)
        with pytest.raises(ValueError, match='未检测到有效探针 JSON|未检测到'):
            mgr.grade_specific_reply(kind='image', text='好的，收到文件了，请问需要我如何处理？', claimed_model='gpt-6.3-astra')

        # 4. Pasting M2 audio JSON while M1 image is selected raises mismatch guidance instead of failing M1
        ans = dict(mgr._specific_pack['answerKey'])
        with pytest.raises(ValueError, match='M2 原生音频'):
            mgr.grade_specific_reply(kind='image', text=json.dumps(ans['audio']), claimed_model='gpt-6.3-astra')

        # 5. Explicit media inability declaration IS properly graded (respecting negative boundaries!)
        g_claude = mgr.grade_specific_reply(
            kind='audio',
            text='I cannot hear or process audio files in this model.',
            claimed_model='claude-opus-5.5',
        )
        assert g_claude['grade']['status'] == 'boundary_consistent' and g_claude['grade']['tone'] == 'ok'

        # 6. Auto-detect single probe JSON works cleanly
        g_auto_img = mgr.grade_specific_reply(kind='auto', text=json.dumps(ans['image']), claimed_model='gpt-6.3-astra')
        assert g_auto_img['grade']['id'] == 'image' and g_auto_img['grade']['status'] == 'native_pass'
        assert g_auto_img['autoDestroyed'] is False

        # 7. Fresh pack: 4-in-1 batch JSON grades all 4 probes in one shot and auto-destroys!
        p2 = mgr.create_specific_pack(claimed_model='gpt-6.3-astra', output_dir=None)
        p2_dir = Path(p2['packDir'])
        ans2 = dict(mgr._specific_pack['answerKey'])
        batch_reply = json.dumps({
            'image': ans2['image'],
            'audio': ans2['audio'],
            'video_av_sync': ans2['video_av_sync'],
            'pdf': ans2['pdf'],
        })
        g_batch = mgr.grade_specific_reply(kind='auto', text=batch_reply, claimed_model='gpt-6.3-astra')
        assert g_batch['gradedBatchCount'] == 4
        assert g_batch['autoDestroyed'] is True
        assert not p2_dir.exists()
        assert all(g['status'] == 'native_pass' for g in g_batch['gradedItems'])
    finally:
        mgr.stop()


def test_desktop_pack_folder_drag_guards_and_client_unsupported_grading(tmp_path, monkeypatch):
    """Verify folder-drag/unattached guards, all-null interception, unsupported_by_client (warn),
    negative-boundary consistency, anti-premature auto-destroy, and strict failure grading."""
    import desktop_probe as DP

    mock_desktop = tmp_path / 'MockDeskClientBoundary'
    mock_desktop.mkdir()
    monkeypatch.setattr(SP, 'resolve_user_desktop_dir', lambda: mock_desktop)

    mi = MI.ModelIdentifier(custom_bank_path=tmp_path / 'c3.json', runs_store_path=tmp_path / 'r3.json')
    mgr = DP.DesktopHarvestManager(mi)
    try:
        pack = mgr.create_specific_pack(claimed_model='gpt-6.3-astra', output_dir=None)
        pack_dir = Path(pack['packDir'])
        sheet_txt = Path(pack['promptSheetPath']).read_text(encoding='utf-8')
        assert 'not_attached' in pack['batchPrompt'] and 'unsupported' in pack['batchPrompt']
        assert '请勿直接拖入整个文件夹' in sheet_txt
        assert all('not_attached' in p['prompt'] for p in pack['prompts'])

        # 1. Exact screenshot repro: 4/4 {"unsupported": true} on vision-capable gpt-6.3-astra
        #    MUST be intercepted (folder-drag / unattached guard) without grading or destroying pack!
        all_unsup = json.dumps({
            'image': {'unsupported': True},
            'audio': {'unsupported': True},
            'video_av_sync': {'unsupported': True},
            'pdf': {'unsupported': True},
        })
        with pytest.raises(ValueError, match='拖入了整个文件夹|未附带'):
            mgr.grade_specific_reply(kind='auto', text=all_unsup, claimed_model='gpt-6.3-astra')
        snap = mgr.snapshot()['specificPack']
        assert snap['gradedCount'] == 0 and snap['destroyed'] is False and pack_dir.is_dir()

        # 2. Explicit {"not_attached": true} (single & batch & plain text) MUST be intercepted
        with pytest.raises(ValueError, match='未收到媒体文件本体|未附带'):
            mgr.grade_specific_reply(kind='image', text='{"not_attached": true}', claimed_model='gpt-6.3-astra')
        with pytest.raises(ValueError, match='未收到实际媒体文件|未附带'):
            mgr.grade_specific_reply(
                kind='auto',
                text=json.dumps({'image': {'not_attached': True}, 'audio': {'not_attached': True}}),
                claimed_model='gpt-6.3-astra',
            )
        with pytest.raises(ValueError, match='未收到媒体文件本体|仅收到路径'):
            mgr.grade_specific_reply(kind='image', text='消息中仅收到文件夹路径，未附带图片文件。', claimed_model='gpt-6.3-astra')
        assert mgr.snapshot()['specificPack']['gradedCount'] == 0 and pack_dir.is_dir()

        # 3. 18:55 repro: all-null JSON on expected-native model MUST be intercepted;
        #    on negative-boundary model (claude-opus-5.5 audio) it grades boundary_consistent!
        with pytest.raises(ValueError, match='全为 null'):
            mgr.grade_specific_reply(kind='image', text='{"target_pos": null, "count_other": null}', claimed_model='gpt-6.3-astra')
        with pytest.raises(ValueError, match='全为 null'):
            mgr.grade_specific_reply(kind='auto', text='{"pulse_count": null, "pitch_sequence": null}', claimed_model='gpt-6.3-astra')
        g_null_claude = mgr.grade_specific_reply(
            kind='audio',
            text='{"pulse_count": null, "pitch_sequence": null}',
            claimed_model='claude-opus-5.5',
        )
        assert g_null_claude['grade']['status'] == 'boundary_consistent' and g_null_claude['grade']['tone'] == 'ok'

        # 4. Real Codex Desktop single-file flow on gpt-6.3-astra:
        #    image + audio pass natively, video_av_sync + pdf return {"unsupported": true} ->
        #    unsupported_by_client (warn, matchedExpectation=None, NOT capability_fail!), auto-destroys!
        p_codex = mgr.create_specific_pack(claimed_model='gpt-6.3-astra', output_dir=None)
        p_codex_dir = Path(p_codex['packDir'])
        ans_codex = dict(mgr._specific_pack['answerKey'])
        codex_reply = json.dumps({
            'image': ans_codex['image'],
            'audio': ans_codex['audio'],
            'video_av_sync': {'unsupported': True},
            'pdf': {'unsupported': True},
        })
        g_codex = mgr.grade_specific_reply(kind='auto', text=codex_reply, claimed_model='gpt-6.3-astra')
        by_id = {g['id']: g for g in g_codex['gradedItems']}
        assert by_id['image']['status'] == 'native_pass' and by_id['image']['tone'] == 'ok'
        assert by_id['audio']['status'] == 'native_pass' and by_id['audio']['tone'] == 'ok'
        assert by_id['video_av_sync']['status'] == 'unsupported_by_client'
        assert by_id['video_av_sync']['tone'] == 'warn' and by_id['video_av_sync']['matchedExpectation'] is None
        assert by_id['pdf']['status'] == 'unsupported_by_client'
        assert by_id['pdf']['tone'] == 'warn' and by_id['pdf']['matchedExpectation'] is None
        assert g_codex['autoDestroyed'] is True and not p_codex_dir.exists()

        # 5. Text-only negative-boundary model (deepseek-v3.2): 4/4 {"unsupported": true}
        #    is allowed and grades boundary_consistent (ok) across all 4 modalities!
        p_text = mgr.create_specific_pack(claimed_model='deepseek-v3.2', output_dir=None)
        p_text_dir = Path(p_text['packDir'])
        g_text = mgr.grade_specific_reply(kind='auto', text=all_unsup, claimed_model='deepseek-v3.2')
        assert g_text['gradedBatchCount'] == 4
        assert all(g['status'] == 'boundary_consistent' and g['tone'] == 'ok' for g in g_text['gradedItems'])
        assert g_text['autoDestroyed'] is True and not p_text_dir.exists()

        # 6. Submitting 4 individual {"unsupported": true} on gpt-6.3-astra marks all 4 as
        #    unsupported_by_client (warn) and MUST NOT auto-destroy (0 effective model grades)!
        p_keep = mgr.create_specific_pack(claimed_model='gpt-6.3-astra', output_dir=None)
        p_keep_dir = Path(p_keep['packDir'])
        for mk in ('image', 'audio', 'video_av_sync', 'pdf'):
            gk = mgr.grade_specific_reply(kind=mk, text='{"unsupported": true}', claimed_model='gpt-6.3-astra')
            assert gk['grade']['status'] == 'unsupported_by_client' and gk['grade']['tone'] == 'warn'
            assert gk['autoDestroyed'] is False
        assert gk['allClientUnsupported'] is True
        assert p_keep_dir.is_dir() and mgr.snapshot()['specificPack']['destroyed'] is False

        # 7. Real wrong answer (non-null, non-unsupported) STILL strictly fails as capability_fail (alert)!
        ans_keep = dict(mgr._specific_pack['answerKey'])
        wrong_pos = [1, 1] if ans_keep['image']['target_pos'] != [1, 1] else [3, 3]
        wrong_cnt = 9
        g_wrong = mgr.grade_specific_reply(
            kind='image',
            text=json.dumps({'target_pos': wrong_pos, 'count_other': wrong_cnt}),
            claimed_model='gpt-6.3-astra',
        )
        assert g_wrong['grade']['status'] == 'capability_fail' and g_wrong['grade']['tone'] == 'alert'
        assert g_wrong['autoDestroyed'] is True and not p_keep_dir.exists()

        # Direct MCP-style call to grade_desktop_specific_reply with {"unsupported": true}
        g_direct = SP.grade_desktop_specific_reply(
            kind='video_av_sync',
            reply_text='{"unsupported": true}',
            expected=ans_codex['video_av_sync'],
            claimed_model='gpt-6.3-astra',
        )
        assert g_direct['status'] == 'unsupported_by_client' and g_direct['tone'] == 'warn'
    finally:
        mgr.stop()


def test_model_profiles_series_catalog_and_drawer_markup(tmp_path, monkeypatch):
    """Verify model_profiles.list_profiles exposes flagship-first series catalog and UI drawer hook."""
    MP._build_model_catalog.cache_clear()
    reg = MP.list_profiles()
    cat = reg.get('catalog') or []
    assert len(cat) >= 80

    by_fam: dict[str, list[dict[str, Any]]] = {}
    for entry in cat:
        by_fam.setdefault(entry['family'], []).append(entry)

    # Newest flagships sort first in every major series
    assert by_fam['openai'][0]['id'] == 'gpt-6.3-astra' and by_fam['openai'][0]['capTag'] == '全模态'
    assert by_fam['google'][0]['id'] == 'gemini-4-neon' and by_fam['google'][0]['capTag'] == '全模态'
    assert any(x['id'] == 'gemini-helium' and x['capTag'] == '全模态' for x in by_fam['google'][:3])
    assert by_fam['anthropic'][0]['id'] == 'claude-opus-5.6' and by_fam['anthropic'][0]['capTag'] == '图+PDF'
    assert by_fam['deepseek'][0]['id'] == 'deepseek-v4.1-flash-1214'
    assert 'ds1214' in by_fam['deepseek'][0]['aliases']
    assert by_fam['qwen'][0]['id'] == 'qwen4-max'
    assert by_fam['zhipu'][0]['id'] == 'glm-5.4'
    assert by_fam['moonshot'][0]['id'] == 'kimi-k3.2-flash'
    assert by_fam['mistral'][0]['id'] == 'mistral-5-flash'
    assert by_fam['tencent'][0]['id'] == 'hy4'
    assert by_fam['minimax'][0]['id'] == 'minimax-m4'

    # Backend serves catalog & index.html wires combobox to drawer
    monkeypatch.setenv('AGENT_BENCH_HOME', str(tmp_path / 'cat-home'))
    state = BenchBackendState(use_live_host=False, auto_weather=False, allow_geo_sync=False, is_capture=True)
    try:
        with TestClient(create_app(state)) as client:
            rp = client.get('/api/fingerprint/profiles?model=gpt')
            assert rp.status_code == 200
            assert len(rp.json()['catalog']) >= 80
            ov = state.build_fingerprint_payload()
            assert len(ov['modelProfiles']['catalog']) >= 80
            idx_html = client.get('/').text
            assert 'id="fp-spec-model-drawer"' in idx_html
            assert 'aria-controls="fp-spec-model-drawer"' in idx_html
    finally:
        state.stop()


def test_c3_c5_c6_reasoning_truncation_never_false_alarms():
    """Reasoning models exhausting max_tokens before emitting text must retry and never falsely flag pollution."""
    calls = []

    def truncating_then_ok(stage, **kwargs):
        calls.append((stage, kwargs.get('max_tokens'), kwargs.get('fixture_key')))
        fk = kwargs.get('fixture_key')
        exp = kwargs.get('fixture_expected') or {}
        if kwargs.get('max_tokens', 0) <= 1024 and fk in ('c3_effect', 'c6_retention'):
            return {'text': '', 'truncated': True, 'promptTokens': 50, 'promptTokensEstimated': False}
        if fk == 'c3_effect':
            return {'text': f'apple-{exp["tag_a"]}', 'truncated': False, 'promptTokens': 50, 'promptTokensEstimated': False}
        if fk == 'c3_priority':
            return {'text': exp['tag_sys'], 'truncated': False, 'promptTokens': 50, 'promptTokensEstimated': False}
        if fk == 'c6_retention':
            return {
                'text': json.dumps({'head': exp['head'], 'mid': exp['mid'], 'tail': exp['tail']}),
                'truncated': False, 'promptTokens': 800, 'promptTokensEstimated': False,
            }
        return {'text': 'NONE', 'truncated': False, 'promptTokens': 50, 'promptTokensEstimated': False}

    c3_ok = CP.run_c3_system_fidelity(truncating_then_ok, seed=7)
    assert c3_ok['status'] == 'system_intact'
    c6_ok = CP.run_c6_retention(truncating_then_ok, seed=7)
    assert c6_ok['status'] == 'retention_intact'

    def always_truncated(stage, **kwargs):
        return {'text': '', 'truncated': True, 'promptTokens': 800, 'promptTokensEstimated': False}

    c3_unavail = CP.run_c3_system_fidelity(always_truncated, seed=7)
    assert c3_unavail['status'] == 'unavailable' and c3_unavail['tone'] == 'muted'
    c5_unavail = CP.run_c5_stateless_canary(always_truncated, seed=7)
    assert c5_unavail['status'] == 'unavailable' and c5_unavail['tone'] == 'muted'
    c6_unavail = CP.run_c6_retention(always_truncated, seed=7)
    assert c6_unavail['status'] == 'unavailable' and c6_unavail['tone'] == 'muted'


def test_workbuddy_bundled_cli_and_shebang_prefix(tmp_path):
    """WorkBuddy bundled cli/bin/codebuddy validates as verified and wraps #!/usr/bin/env node with node."""
    import bench_core as BC
    from agent_discovery.validation import validate_manual_path

    wb_root = tmp_path / 'WorkBuddy'
    wb_root.mkdir(parents=True, exist_ok=True)
    (wb_root / 'WorkBuddy.exe').write_bytes(b'MZ' + b'\x00' * 128)
    cb_dir = wb_root / 'versions' / '5.13.2' / 'resources' / 'app.asar.unpacked' / 'cli' / 'bin'
    cb_dir.mkdir(parents=True)
    (cb_dir.parent / 'package.json').write_text('{"name":"codebuddy-code","version":"1.0.0"}', encoding='utf-8')
    cb_script = cb_dir / 'codebuddy'
    cb_script.write_text('#!/usr/bin/env node\nconsole.log("ok");\n', encoding='utf-8')

    out_wb = validate_manual_path('workbuddy', 'cli', cb_script)
    assert out_wb.ok is True and out_wb.validation_status == 'verified'
    # Cross-product isolation: WorkBuddyAI must reject WorkBuddy's bundled script, and standalone codebuddy must still be rejected for workbuddy
    standalone = tmp_path / 'standalone' / 'codebuddy'
    standalone.parent.mkdir(parents=True)
    (standalone.parent / 'package.json').write_text('{"name":"codebuddy-code","version":"1.0.0"}', encoding='utf-8')
    standalone.write_text('#!/usr/bin/env node\nconsole.log("ok");\n', encoding='utf-8')
    out_bad = validate_manual_path('workbuddy', 'cli', standalone)
    assert out_bad.ok is False and out_bad.error_code == 'IDENTITY_MISMATCH'

    exe, prefix, req_rt, rt_ok = BC._build_cli_argv_prefix(cb_script)
    assert req_rt == 'Node.js'
    if shutil.which('node') or shutil.which('node.exe'):
        assert rt_ok is True and len(prefix) == 2 and prefix[1] == str(cb_script)


def test_desktop_pack_allows_windows_short_path_but_rejects_junction(tmp_path):
    """Windows 8.3 short-name ancestors (e.g. RUNNER~1) must succeed, while junctions fail closed."""
    import os
    long_parent = tmp_path / 'runneradmin-long-profile-dir'
    long_parent.mkdir(parents=True, exist_ok=True)
    base_for_pack = long_parent
    if os.name == 'nt':
        import ctypes
        buf = ctypes.create_unicode_buffer(1024)
        n = ctypes.windll.kernel32.GetShortPathNameW(str(long_parent), buf, len(buf))
        if n > 0 and buf.value:
            base_for_pack = Path(buf.value)

    target = base_for_pack / 'pack-short-ok'
    pack = SP.build_desktop_specific_pack(
        claimed_model='gpt-6.3-astra', output_dir=target, include_modalities=('image',),
    )
    assert SP.owned_pack(pack) is True
    assert SP.destroy_desktop_specific_pack(target, expected_code=pack['sessionCode']) is True
    assert not target.exists()

    if os.name == 'nt':
        import subprocess
        real_dir = tmp_path / 'real-dest'
        real_dir.mkdir()
        junc_dir = tmp_path / 'junc-parent'
        mk = subprocess.run(
            ['cmd', '/c', 'mklink', '/J', str(junc_dir), str(real_dir)],
            capture_output=True, text=True,
        )
        if mk.returncode == 0:
            try:
                with pytest.raises(ValueError):
                    SP.build_desktop_specific_pack(
                        claimed_model='gpt-6.3-astra',
                        output_dir=junc_dir / 'pack-via-junction',
                        include_modalities=('image',),
                    )
            finally:
                subprocess.run(['cmd', '/c', 'rmdir', str(junc_dir)], capture_output=True)






