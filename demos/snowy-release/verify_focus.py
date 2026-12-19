"""Temporary backend, synthetic data and isolated Edge; launch no installed agents."""
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZIP_DEFLATED
import asyncio
import json
import os
import threading
import time

import uvicorn
from verify_collab_ui import browser, wait, _pick_free_port
from backend_server import BenchBackendState, create_app
from build_focus_penpot import package, OUT

HERE = Path(__file__).resolve().parent
E = HERE/'evidence'


def test_preview(cdp,tmp):
    edited = tmp/'design.penpot'
    with ZipFile(OUT) as source, ZipFile(edited,'w',ZIP_DEFLATED) as dest:
        for path in source.namelist():
            data = source.read(path)
            for token, color in [(b'[bench.focus.sixcell]', '#f5efee'),(b'[bench.focus.sixproof]','#f8eaea'),(b'[bench.focus.provider]', '#f4faff'), (b'[bench.focus.providerpick]', '#baddec'),
                                 (b'[bench.focus.customapi]', '#e0f0f3')]:
                if path.endswith('.json') and token in data:
                    shape = json.loads(data)
                    shape['fills'][0]['fillColor'] = color
                    data = json.dumps(shape).encode()
            if path.endswith('.json') and b'[bench.focus.meter]' in data:
                shape = json.loads(data)
                shape['fills'][0]['fillColor'] = '#aabbcc'
                data = json.dumps(shape).encode()
            if path.endswith('.json') and b'[bench.focus.banner]' in data:
                shape = json.loads(data)
                shape['fills'][0]['fillColor'] = '#faeede'
                for k in range(1,5):
                    shape['r'+str(k)] = 8
                data = json.dumps(shape).encode()
            if path.endswith('.json') and b'[bench.focus.arc]' in data:
                shape=json.loads(data)
                shape['strokes'][0].update(strokeColor='#203040',strokeWidth=12)
                data=json.dumps(shape).encode()
            dest.writestr(path,data)
    root = cdp.command('DOM.getDocument')['root']['nodeId']
    node = cdp.command('DOM.querySelector',nodeId=root,selector='#focus-file')['nodeId']
    for path,expect in [(edited,'8px'),(OUT,'14px')]:
        cdp.command('DOM.setFileInputFiles',nodeId=node,files=[str(path)])
        wait(lambda:cdp.expr('getComputedStyle(q(".session-banner")).borderTopLeftRadius')==expect,6)
        if path == edited:
            assert cdp.expr("document.documentElement.style.getPropertyValue('--focus-sixcell')") == '#f5efee'
            assert cdp.expr("document.documentElement.style.getPropertyValue('--focus-sixproof')") == '#f8eaea'
            assert cdp.expr("document.documentElement.style.getPropertyValue('--focus-provider')") == '#f4faff'
            assert cdp.expr("document.documentElement.style.getPropertyValue('--focus-providerpick')") == '#baddec'
            assert cdp.expr("document.documentElement.style.getPropertyValue('--focus-customapi')") == '#e0f0f3'
            assert cdp.expr("document.documentElement.style.getPropertyValue('--focus-meter')") == '#aabbcc'
            wait(lambda:cdp.expr("q('#gauge-speed')._design.some(p=>p.part==='progress' && p.stroke==='#203040' && Math.abs(p.strokeWidth-12)<.01)"))
            assert cdp.expr('getComputedStyle(q(".session-banner")).backgroundColor')=='rgb(250, 238, 222)'
        else:
            assert not cdp.expr("document.documentElement.style.getPropertyValue('--focus-banner')")
            assert not cdp.expr("document.documentElement.style.getPropertyValue('--focus-customapi')")


def verify(cdp,state,tmp):
    ev = cdp.expr
    ev("""window.q=s=>document.querySelector(s);window.all=s=>Array.from(document.querySelectorAll(s));
       window.click=s=>q(s).click();window.typeIn=(s,v)=>{q(s).value=v;q(s).dispatchEvent(new Event('input'))};
       window.errors=[];window.onerror=(msg)=>errors.push(msg);window.onunhandledrejection=e=>errors.push(String(e.reason)); true""")
    def ready(test):
        try:
            wait(lambda:ev(test),5)
        except AssertionError:
            raise AssertionError((test,ev("all('#fp-provider-drawer button').map(b=>{let r=b.getBoundingClientRect();return [r.x,r.y,r.width,b.scrollWidth,b.clientWidth,document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)?.outerHTML.slice(0,90)]})"),ev("q('#page-fingerprint').innerText.slice(0,800)"),ev('errors'),ev("q('#footer-status').innerText"))) from None
    def resize(w,h):
        cdp.command('Emulation.setDeviceMetricsOverride',width=w,height=h,deviceScaleFactor=1,mobile=False)
        time.sleep(.2)
    def key(name,code):
        for kind in ('keyDown','keyUp'):
            cdp.command('Input.dispatchKeyEvent',type=kind,key=name,windowsVirtualKeyCode=code)
    def capture(name,selector='#app-shell'):
        time.sleep(.42)
        scene=ev(f"measureFocus('{name}','{selector}')")
        print(name,len(scene['layers']),flush=True)
        scenes.append(scene)
    def page(target):
        ev(f"__benchPrepareCapture('{target}')")
        time.sleep(.24)
    scenes=[]
    ready("q('#footer-status').textContent.includes('正常')")
    resize(1480,950)
    ev((HERE/'measure_focus.js').read_text('utf8'))
    cdp.command('Emulation.setEmulatedMedia',features=[{'name':'prefers-reduced-motion','value':'reduce'}])
    page('monitor')
    capture('实时监控')
    assert ev("q('.topbar').offsetHeight===52 && q('#health-alert').offsetHeight===0")
    page('personalize')
    capture('季节与天气','#page-personalize')
    ev("click('#btn-pers-warn');click('#btn-pers-tokens')")
    capture('告警与色值','.hero-stage-card')
    ev("click('#btn-pers-warn');click('#btn-pers-tokens')")
    page('monitor')
    for weather,title in [('clear-day','晴天'),('cloudy','多云'),('rainy','雨天'),('snowy','瑞雪')]:
        page('weather-'+weather)
        capture(title,'.dual-gauge-grid')
    page('weather-snowy')
    page('collab')
    capture('协作概览','#page-collab')
    page('monitor')
    assert ev("q('#page-monitor').scrollHeight===q('#page-monitor').clientHeight")
    assert ev("all('#monitor-source-rail button').length") == 6
    ev("click('#session-detail')")
    ready("q('#drawer-body h3')?.textContent===q('#mon-session-title').textContent")
    key('Escape',27)
    ev("click('#btn-next-session')")
    ready("q('#mon-session-counter').textContent.includes('2/2')")
    ev("q('#session-select').selectedIndex=0;q('#session-select').dispatchEvent(new Event('change'))")
    ready("q('#mon-session-counter').textContent.includes('1/2')")
    page('agent')
    capture('评测任务')
    assert ev("all('#scope-select option').length") == 14
    ev("q('#agent-task-tbody tr').focus()")
    key('Enter',13)
    ready("q('#drawer-body details') && q('.main-shell').inert")
    assert ev("all('.drawer-event').length")>8
    capture('任务详情','#task-drawer')
    key('Escape',27)
    assert ev("document.activeElement.matches('#agent-task-tbody tr')")
    key('/',191)
    assert ev("document.activeElement.id") == 'agent-search-input'
    ev("typeIn('#agent-search-input','nothing');click('#agent-search-clear')")
    time.sleep(.25)
    assert ev("all('#agent-task-tbody tr').length") == 3
    ev("typeIn('#agent-search-input','Qoder')")
    ready("all('#agent-task-tbody tr').length === 1")
    ev("click('#btn-reset-filters');click('th[data-sort=tps]');click('th[data-sort=tps]')")
    assert ev("q('#agent-task-tbody tr td:nth-child(5)').textContent")=='70.0'
    ev("click('#agent-status-rail [data-key=queued]');click('#agent-scope-rail [data-key=\"desktop:all\"]')")
    ready("all('#agent-task-tbody tr').length===10")
    ev("q('#scope-select').value='desktop:codex';q('#scope-select').dispatchEvent(new Event('change'))")
    ready("all('#agent-task-tbody tr').length===2")
    page('models')
    ev("typeIn('#model-search','hydrogen')")
    assert ev("all('.agent-card').length") == 1
    capture('模型搜索','#page-models')
    ev("typeIn('#model-search','xxnomatch');click('#model-reset')")
    assert ev("all('.agent-card').length") == 13
    page('fingerprint')
    ready("all('#fp-l0-tbody tr').length === 13 && all('#fp-ident-result .fp-rank-row').length >= 5 && q('#fp-ident-result').textContent.includes('deepseek-v4.1-flash-1214')")
    assert 'NaN' not in ev("q('#fp-ident-result').textContent")
    # One provider selection is shared by the two HTTP forms in this offline fixture.
    def provider_closed(name):
        ready("q('button#fp-provider-toggle[aria-expanded=false]')"
              " && !q('#fp-provider-drawer').checkVisibility({opacityProperty:true,visibilityProperty:true})"
              f" && q('#fp-provider-name').innerText.trim() === '{name}'")
        assert ev("q('#fp-provider-modal').hidden")
    def open_provider():
        ev("click('#fp-provider-toggle')")
        ready("""q('#fp-provider-toggle[aria-expanded=true]') && all('#fp-provider-drawer [data-provider-id]').length === 3
              && all('#fp-provider-drawer button').every(b=>{
                const r=b.getBoundingClientRect();
                return b.scrollWidth <= b.clientWidth+2 && b.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
              })""")
    def choose(name):
        ev(f"all('#fp-provider-drawer [data-provider-id]').find(b=>b.innerText.trim()==='{name}').click()")
        provider_closed(name)
    def custom_form(pane):
        provider_closed('自定义配置')
        ready(f"q('#fp-pane-{pane}').checkVisibility()")
        ev("click('#fp-provider-settings-btn')")
        ready("q('#fp-provider-modal').checkVisibility() && q('#fp-set-endpoint').value==='https://sample.invalid/v1'")
        assert ev("""all('#fp-provider-modal').length===1 && all('#fp-set-key').length===1 &&
             all('#fp-set-endpoint').length===1 && q('#fp-set-key[type=password]').checkVisibility()
             && !q('#fp-set-key').value && q('#fp-set-endpoint').getBoundingClientRect().bottom<=q('#fp-set-key').getBoundingClientRect().top""")
    assert ev("!q('#fp-kpi-observed,#fp-id-endpoint,#fp-id-apikey,#fp-endpoint-input,#fp-apikey-input,:is(#fp-pane-identify,#fp-pane-probe) input:is([type=url],[type=password])')")
    provider_closed('未配置接口')
    assert ev("!q('#fp-provider-drawer [data-provider-id]')")
    providers=['opencode go','D1 api','自定义配置']
    for i,name in enumerate(providers):
        ev("click('#fp-provider-settings-btn');click('.fp-set-tab-new')")
        ready("!q('#fp-provider-modal').hidden && !q('#fp-set-key').value && !q('#fp-set-endpoint').value")
        url=['https://go.invalid/v1','https://d1.invalid/v1','https://sample.invalid/v1'][i]
        ev(f"typeIn('#fp-set-name','{name}');typeIn('#fp-set-endpoint','{url}');click('#fp-set-save')")
        provider_closed(name)
    open_provider()
    assert ev("all('#fp-provider-drawer [data-provider-id]').map(b=>b.textContent.trim())")==providers
    choose('opencode go')
    open_provider()
    capture('供应商抽屉 · 展开','#page-fingerprint')
    assert set(providers) <= {layer.get('text') for layer in scenes[-1]['layers']}
    key('Escape',27)
    provider_closed('opencode go')
    assert ev("document.activeElement.id === 'fp-provider-toggle'")
    open_provider()
    choose('D1 api')
    ev("click('#fp-tab-probe')")
    ready("q('#fp-pane-probe').offsetHeight > 0")
    provider_closed('D1 api')
    capture('供应商切换 · D1 api','#page-fingerprint')
    assert any(layer.get('text') == 'D1 api' for layer in scenes[-1]['layers'])
    open_provider()
    choose('opencode go')
    ev("click('#fp-tab-identify')")
    ready("q('#fp-pane-identify').offsetHeight > 0")
    provider_closed('opencode go')
    open_provider()
    for direction,code,expected in [('ArrowDown',40,'D1 api'),('ArrowDown',40,'自定义配置'),
                                    ('ArrowUp',38,'D1 api'),('ArrowDown',40,'自定义配置')]:
        key(direction,code)
        assert ev("document.activeElement.innerText.trim()")==expected
    key(' ',32)
    custom_form('identify')
    capture('自定义配置 · HTTP 表单','#fp-provider-modal')
    custom_labels={'自定义配置','接口地址 / 端口','API Key','保存并启用'}
    assert custom_labels <= {layer.get('text') for layer in scenes[-1]['layers']}, [l.get('text') for l in scenes[-1]['layers']]
    ev("click('#fp-set-cancel');click('#fp-id-fetch-models')")
    ready("!q('#fp-id-fetch-models').disabled && all('#fp-id-model-picker option').length >= 5"
          " && q('#fp-id-models-count').innerText.includes('离线演示')")
    ev("click('#fp-tab-probe');click('#fp-mode-http')")
    custom_form('probe')
    ev("click('#fp-set-cancel');click('#fp-mode-cli')")
    ready("!q('#fp-provider-modal').checkVisibility()")
    ev("click('#fp-mode-http');click('#fp-tab-identify')")
    custom_form('identify')
    ev("click('#fp-set-cancel')")
    open_provider()
    choose('opencode go')
    assert not ev("q('#fp-id-model-picker-wrap').offsetHeight")
    # Verify one-click /v1/models fetch & custom animated dropdown opening/selection in HTTP mode
    ev("click('#fp-id-fetch-models')")
    ready("!q('#fp-id-model-picker-wrap').classList.contains('hidden') && all('#fp-id-model-picker option').length >= 5")
    ev("q('#fp-id-protocol').closest('.ui-select-wrap').querySelector('.ui-select-trigger').click()")
    ready("q('.ui-select-menu').dataset.open === 'true' && all('.ui-select-menu .ui-select-option').length === 3")
    ev("window.BenchSelect.close()")
    capture('模型指纹盲测','#page-fingerprint')
    # Verify reference bank drawer (top-down unfold + official updater button + search)
    ev("click('#fp-bank-toggle-btn')")
    ready("!q('#fp-bank-drawer').classList.contains('hidden') && all('#fp-bank-list .fp-bank-item').length >= 5 && !!q('#fp-bank-update-btn')")
    ev("click('#fp-bank-update-btn')")
    ready("!q('#fp-bank-update-btn').disabled")
    ev("typeIn('#fp-bank-search','ds1214')")
    ready("all('#fp-bank-list .fp-bank-item').length === 1 && q('#fp-bank-list').textContent.includes('deepseek-v4.1-flash-1214')")
    ev("typeIn('#fp-bank-search','claude-opus-4.6')")
    ready("all('#fp-bank-list .fp-bank-item').length === 1")
    ev("typeIn('#fp-bank-search','');click('#fp-bank-toggle-btn')")
    # Verify cross-time channel drift card renders on seeded stale 1017 run
    ev("all('#fp-ident-result [data-fp-ident]')[1].click()")
    ready("!!q('#fp-ident-result .fp-drift-card[data-status=alert]') && q('#fp-ident-result').textContent.includes('跨时间异动')")
    # Verify open-set rejection -> one-click official enrollment -> re-identification Top-1
    ev("q('#fp-id-sim-select').value='unenrolled_new';q('#fp-id-sim-select').dispatchEvent(new Event('change'));click('#fp-id-run-btn')")
    ready("!q('#fp-id-run-btn').disabled && q('#fp-ident-result').textContent.includes('开集拒识')")
    ev("click('#fp-enroll-toggle-btn')")
    ready("!!q('#fp-enroll-submit-btn')")
    ev("click('#fp-enroll-submit-btn')")
    ready("q('#fp-kpi-bank-sub').textContent.includes('自收录 1')")
    ev("click('#fp-id-run-btn')")
    ready("!q('#fp-id-run-btn').disabled && q('#fp-ident-result').textContent.includes('仅与本机参考相似') && q('#fp-ident-result').textContent.includes('openai/gpt-6-luna')")
    assert ev("!q('#fp-ident-result [data-check=effort]')")
    # Exercise the same six-check controls used by the desktop client.
    for scenario in ('ds1214_match','ds1214_triple','mixed_claude_qwen'):
        ev(f"q('#fp-id-sim-select').value='{scenario}';q('#fp-id-sim-select').dispatchEvent(new Event('change'))")
        if scenario.startswith('ds'):
            ev("click('#fp-check-six')")
        if scenario=='ds1214_triple':
            assert ev("q('#fp-pair-ref').options.length>=2")
            ev("q('#fp-pair-ref').selectedIndex=1")
        ev("click('#fp-id-run-btn')")
        wait(lambda:ev("!q('#fp-id-run-btn').disabled"),20)
        ready("all('.six-item').length===5 && all('.six-key').some(b=>b.innerText.includes('混合路由'))")
        assert ev("!['计费','服务端签名','上下文'].some(x=>q('.six-report').innerText.includes(x))")
        if scenario=='ds1214_match':
            assert ev("q('.six-report').innerText.includes('8/8')")
            capture('五项联检 · 同族复核','#fp-pane-identify')
        if scenario=='ds1214_triple':
            assert ev("q('.six-report').innerText.includes('6/8')")
            capture('五项联检 · 跨族分歧','.six-report')
        if scenario=='mixed_claude_qwen':
            assert ev("q('#fp-ident-result').innerText.includes('分布异常待复核')")
        ev("click('[data-six=proof]')")
        ready("!q('#six-why').hidden")
        if scenario=='ds1214_triple':
            assert ev("q('#six-why').innerText.includes('退步 2') && q('#six-why').innerText.includes('8 组可比')")
        capture('逐题依据 · '+scenario,'.six-report')
        ev("click('[data-six=proof]')")
        ready("q('#six-why').hidden")
    ev("click('#fp-check-short')")
    # Verify Group + Model creation -> Snapshot pinning under Group/Model -> Direct Capability Probe comparison
    ev("click('#fp-group-add-btn')")
    ready("!q('#fp-group-drawer').classList.contains('hidden')")
    # No built-in presets in a clean install: create the baseline snapshot through the real UI.
    ready("q('#fp-group-toggle-btn').textContent.trim()==='分组快照'")
    ev("typeIn('#fp-new-group-input','冷启动基准');click('#fp-new-group-submit')")
    ready("q('#fp-group-select').selectedOptions[0]?.textContent.includes('冷启动基准 (0)')")
    ev("typeIn('#fp-new-model-input','deepseek-v4.1-flash-1214');click('#fp-new-model-submit')")
    ready("q('#fp-group-select').selectedOptions[0]?.textContent.includes('冷启动基准 (1)')")
    ev("q('#fp-id-sim-select').value='ds1214_match';q('#fp-id-sim-select').dispatchEvent(new Event('change'));click('#fp-id-run-btn')")
    wait(lambda:ev("!q('#fp-id-run-btn').disabled"),10)
    ev("click('#fp-ident-snapshot-btn')")
    ready("q('#fp-ident-snapshot-btn').disabled && q('#fp-group-toggle-btn').textContent.includes('分组快照 (1)')")
    ev("typeIn('#fp-new-group-input','测试分组A');click('#fp-new-group-submit')")
    ready("q('#fp-group-list').textContent.includes('测试分组A') && q('#fp-group-select').selectedOptions[0]?.textContent.includes('测试分组A (0)')")
    ev("typeIn('#fp-new-model-input','deepseek-v4.1-flash-1214');click('#fp-new-model-submit')")
    ready("q('#fp-group-list').textContent.includes('deepseek-v4.1-flash-1214') && q('#fp-group-model-select').options.length >= 1 && q('#fp-group-select').selectedOptions[0]?.textContent.includes('测试分组A (1)')")
    ev("q('#fp-id-sim-select').value='ds1214_match';q('#fp-id-sim-select').dispatchEvent(new Event('change'));click('#fp-id-run-btn')")
    wait(lambda:ev("!q('#fp-id-run-btn').disabled"),10)
    ev("click('#fp-ident-snapshot-btn')")
    ready("q('#fp-ident-snapshot-btn').disabled && q('#fp-group-toggle-btn').textContent.includes('分组快照 (2)')")
    capture('分组与模型快照','#page-fingerprint')
    # Verify groups are isolated per channel (switching to D1 api / CLI hides opencode go groups)
    open_provider()
    choose('D1 api')
    provider_closed('D1 api')
    ready("!q('#fp-group-list').textContent.includes('测试分组A') && q('#fp-group-select').disabled && q('#fp-group-model-select').disabled && q('#fp-group-toggle-btn').textContent.trim() === '分组快照'")
    ev("typeIn('#fp-new-group-input','D1 独立组');click('#fp-new-group-submit')")
    ready("q('#fp-group-list').textContent.includes('D1 独立组') && q('#fp-group-channel-badge').textContent.includes('D1 api')")
    open_provider()
    choose('opencode go')
    provider_closed('opencode go')
    ready("q('#fp-group-list').textContent.includes('测试分组A') && !q('#fp-group-list').textContent.includes('D1 独立组') && q('#fp-group-toggle-btn').textContent.includes('分组快照 (2)')")
    ev("click('#fp-id-mode-cli')")
    ready("!q('#fp-group-list').textContent.includes('测试分组A') && q('#fp-group-toggle-btn').textContent.trim() === '分组快照'")
    ev("click('#fp-id-mode-http')")
    ready("q('#fp-group-list').textContent.includes('测试分组A') && q('#fp-group-toggle-btn').textContent.includes('分组快照 (2)')")
    ev("click('#fp-group-toggle-btn')")
    ready("q('#fp-group-drawer').classList.contains('hidden')")
    # Verify direct snapshot comparison in Capability Probe tab
    ev("click('#fp-tab-probe');click('#fp-mode-http');click('#fp-suite-quick');click('#fp-run-btn')")
    wait(lambda:ev("!q('#fp-run-btn').disabled"),10)
    ready("!!q('#fp-result-panel .fp-snap-compare') && q('#fp-result-panel').textContent.includes('测试分组A / deepseek-v4.1-flash-1214')")
    capture('能力探针 · 分组快照直接比对','#fp-pane-probe')
    ev("click('#fp-tab-identify')")
    # Verify Tab 1 Channel 3: Desktop Harvest (log harvest + paste)
    ev("click('#fp-id-mode-desktop')")
    ready("!q('#fp-id-desktop-fields').classList.contains('hidden') && q('#fp-desk-prompt-box').value.includes('[BENCH-FP:')")
    ev("click('#fp-desk-harvest-btn')")
    ready("q('#fp-desk-session-badge').textContent.includes('1 轮')")
    capture('桌面端回采盲测','#page-fingerprint')
    # Verify Tab 2: L1 Degradation & Capability Probe + ETA/Finish Clock
    ev("click('#fp-tab-probe');click('#fp-mode-cli')")
    ready("!q('#fp-pane-probe').classList.contains('hidden') && q('#fp-probe-eta-bar').textContent.includes('预计结束')")
    ev("click('#fp-run-btn')")
    ready("!q('#fp-run-btn').disabled && all('#fp-result-panel .fp-hist-chip').length >= 3")
    ev("click('#fp-mode-http')")
    assert ev("!q('#fp-suite-cache')")
    page('fingerprint-budget')
    ready("!!q('#fp-result-panel [data-check=budget][data-state=anomaly]')")
    capture('输出计量超限','#fp-result-panel')
    page('fingerprint-quick')
    ready("!q('#fp-run-btn').disabled && !q('#fp-result-panel [data-check=cache]') && q('#fp-result-panel').textContent.includes('四题通过')")
    ev("click('#fp-save-baseline')")
    ready("q('#fp-save-baseline').disabled")
    ev("click('#fp-run-btn')")
    ready("!!q('#fp-result-panel .fp-diff-banner')")
    capture('能力筛查 · 同题复测','#fp-pane-probe')
    ev("click('#fp-suite-full');click('#fp-run-btn')")
    ready("!q('#fp-run-btn').disabled && !q('#fp-result-panel [data-check=effort]') && q('#fp-result-panel').textContent.includes('同题档位对照')")
    capture('完整检测 · 证据','#fp-result-panel')
    ev("click('#fp-mode-cli')")
    # Compatibility modules are test-only. Do not reinstate a removed proxy in the desktop.
    from qa import local_proxy, bench_fingerprint_mcp
    assert ev("!q('#fp-tab-desktop-tools,#fp-pane-desktop-tools,#fp-mcp-json,#fp-proxy-tbody')")
    assert 'agent-bench-fingerprint' in json.dumps(bench_fingerprint_mcp.build_mcp_integration_snippets(HERE))
    assert len(local_proxy.LocalObservationProxy().simulate_demo_traffic()['events']) >= 3
    capture('桌面端回采与通道隔离','#page-fingerprint')
    # Verify L0 Matrix capture & search
    page('fingerprint-l0')
    capture('被动指纹矩阵','#page-fingerprint')
    ev("typeIn('#fp-search-input','Codex')")
    ready("all('#fp-l0-tbody tr').length === 1")
    ev("typeIn('#fp-search-input','')")
    ready("all('#fp-l0-tbody tr').length === 13")
    page('degraded')
    ready("q('#health-alert').textContent.includes('运行异常') && q('#health-info').textContent.includes('运行异常')")
    capture('运行异常','#mon-live-content')
    ev("click('#btn-health-goto-fp')")
    ready("document.body.dataset.activePage==='fingerprint'")
    page('normal')
    page('models')
    ev("click('[data-monitor-agent=codex]')")
    ready("document.body.dataset.activePage==='monitor' && q('#mon-agent-name').textContent==='Codex'")
    ev("click('#monitor-source-rail [data-key=auto]')")
    ready("q('#mon-agent-name').textContent==='Antigravity'")
    page('warning')
    ready("q('#ctx-badge').textContent==='告警'")
    capture('上下文告警','#mon-live-content')
    ev("click('#health-alert')")
    ready("q('#task-drawer').dataset.state==='open' && !!q('#drawer-body h3')")
    key('Escape',27)
    page('zero')
    capture('零值','.dual-gauge-grid')
    assert ev("q('#gauge-speed').getAttribute('aria-label')") == '0.0 token/s'
    assert ev("q('#gauge-speed').getAttribute('aria-description')")
    page('missing')
    capture('缺测','.dual-gauge-grid')
    assert ev("q('#ctx-badge').textContent")=='无数据'
    page('normal')
    page('monitor-expanded')
    assert ev("all('#monitor-source-rail button').length")==14
    assert 'edit_file' in ev("q('#mon-tool-bars').textContent")
    capture('全部来源与工具名称','#page-monitor')
    page('monitor-empty')
    capture('暂无运行会话','#mon-empty-state')
    ev("click('#btn-mon-goto-agent')")
    ready("q('#scope-select').value==='desktop:claude' && all('#agent-task-tbody tr').length===1")
    page('monitor')
    ev("click('#monitor-source-rail [data-key=auto]');click('#source-toggle')")
    ready("!q('#mon-live-content').classList.contains('hidden')")
    resize(760,600)
    capture('窄窗来源与会话','.session-banner')
    assert ev("q('#mon-status-pill').scrollHeight<=q('#mon-status-pill').clientHeight+1")
    page('agent')
    ev("click('#agent-scope-rail [data-key=all]')")
    ready("all('#agent-task-tbody tr').length===3")
    ev("click('#overview-toggle')")
    assert ev("q('#agent-overview').offsetHeight===0")
    assert ev("q('#page-agent .table-wrap').scrollWidth<=q('#page-agent .table-wrap').clientWidth+1")
    capture('窄窗任务列表','#page-agent')
    ev("click('#overview-toggle')")
    page('personalize')
    ev("click('#btn-pers-pause')")
    capture('静态预览与手动主题','.hero-stage-card')
    ev("click('#btn-pers-pause')")
    resize(1480,950)
    # Verify integrated AgentHub 8-page workbench & capture key scenes into Penpot
    page('hub-home')
    ready("q('#page-hub-home .hub-kpi-grid') && all('#page-hub-home .hub-file-table tbody tr').length >= 1")
    capture('AgentHub 工作总览','#page-hub-home')
    page('hub-files')
    ready("all('#page-hub-files .hub-file-table tbody tr').length >= 1")
    capture('AgentHub 文件中心','#page-hub-files')
    ev("q('#page-hub-files .hub-file-table tbody tr').click()")
    ready("q('#task-drawer').dataset.state==='open' && q('#drawer-body').textContent.includes('保护等级核查')")
    key('Escape',27)
    page('hub-tasks')
    ready("all('#page-hub-tasks .hub-table tbody tr').length >= 2")
    capture('AgentHub 任务中心','#page-hub-tasks')
    page('hub-storage')
    ready("Boolean(q('#page-hub-storage .hub-bar-list'))")
    capture('AgentHub 存储分析','#page-hub-storage')
    page('hub-connect')
    ready("q('#page-hub-connect').textContent.includes('BenchLink')")
    capture('AgentHub 数据与连接','#page-hub-connect')
    for w,h in [(760,600),(920,700),(1060,760),(1180,760),(1366,768),(1480,950)]:
        resize(w,h)
        for route in ['monitor','agent','models','fingerprint','personalize','collab','hub-home','hub-clients','hub-tasks','hub-files','hub-projects','hub-results','hub-storage','hub-connect']:
            page(route)
            leaks=ev("""all('.page-view[data-active=true],.topbar,.session-banner,.gauge-card,.agent-control-bar,.models-grid,.kpi-strip,.fp-page,.check-status,.check-results,.hub-page,.hub-kpi-grid')
                    .filter(el=>el.scrollWidth>el.clientWidth+2).map(el=>[el.className,el.scrollWidth-el.clientWidth])""")
            assert not leaks,(w,route,leaks)
            if route == 'fingerprint':
                open_provider()
                key('Escape',27)
                provider_closed('opencode go')
                open_provider()
                choose('自定义配置')
                custom_form('identify')
                assert ev("""all('#page-fingerprint,.fp-page,#fp-provider-modal .fp-modal-card').every(el=>el.scrollWidth<=el.clientWidth+2)
                          && all('#fp-provider-modal .fp-modal-card input').every(el=>{
                              const r=el.getBoundingClientRect();
                              return r.left>=0 && r.right<=innerWidth+1;
                          })"""), (w,h)
                ev("click('#fp-set-cancel');q('#page-fingerprint').scrollTop=0")
                open_provider()
                choose('opencode go')
                provider_closed('opencode go')
    page('monitor')
    # Count real dial redraws (excluded from the design recording).
    ev("""window.drawCount=0;const draw=BenchGauges.WeatherDial.prototype.draw;
       BenchGauges.WeatherDial.prototype.draw=function(...a){drawCount++;return draw.apply(this,a)};true""")
    def draws():
        ev('drawCount=0')
        time.sleep(.5)
        return ev('drawCount')
    assert draws()==0
    cdp.command('Emulation.setEmulatedMedia',features=[{'name':'prefers-reduced-motion','value':'no-preference'}])
    time.sleep(1.5)
    active=draws()
    assert active>0
    page('personalize')
    ev("click('#btn-pers-pause')")
    time.sleep(.25)
    assert draws()==0
    ev("click('#btn-pers-pause')")
    assert draws()>0
    page('agent')
    assert draws()==0
    cdp.command('Emulation.setEmulatedMedia',features=[{'name':'prefers-reduced-motion','value':'reduce'}])
    print('Canvas redraws / 500ms: active',active,'reduced 0 paused 0 agent 0')
    # Demonstrate bounded DOM and no hidden-page rendering during burst updates.
    am=state.build_agent_monitor_payload('all','24h')
    rows=am['rows']
    am['rows']=[{**rows[i%3],'title':'A'*160,'key':str(i)} for i in range(1001)]
    page('agent')
    ready("all('#agent-task-tbody tr').length===3")
    am['overview']['health']['loop_state']='high'
    state.broadcast({'type':'snapshot','agentMonitor':am})
    ready("all('#agent-task-tbody tr').length===40")
    assert ev("q('#ov-loop').textContent")=='高风险'
    ev("click('#page-next')")
    assert ev("q('#page-count').textContent")=='2 / 26'
    page('monitor')
    state.broadcast({'type':'snapshot','agentMonitor':state.build_agent_monitor_payload()})
    time.sleep(.15)
    assert ev("all('#agent-task-tbody tr').length")==40
    page('agent')
    assert ev("all('#agent-task-tbody tr').length")==3
    page('monitor')
    # Force a connection drop on the temporary local server only.
    for client in list(state._clients):
        asyncio.run_coroutine_threadsafe(client.close(),state._loop).result(timeout=3)
    ready("q('#footer-status').dataset.offline==='true'")
    ready("q('#footer-status').dataset.offline==='false'")
    ev("click('#btn-topbar-refresh')")
    ready("q('#btn-topbar-refresh').dataset.refreshing==='true'")
    ready("q('#btn-topbar-refresh').dataset.refreshing==='false'")
    assert not ev('errors'),ev('errors')
    (E/'focus-layout.json').write_text(json.dumps(scenes,ensure_ascii=False),'utf8')
    (E/'icons').mkdir(exist_ok=True)
    for scene in scenes:
        for layer in scene['layers']:
            if layer['type']=='asset':
                (E/'icons'/(layer['id']+'.png')).write_bytes(state.get_agent_logo_png(layer['id']))
    package()
    ev("document.activeElement.blur();window.f4pick=false;q('#focus-file').addEventListener('click',e=>{e.preventDefault();window.f4pick=true},{once:true});true")
    key('F4',115)
    assert ev("window.f4pick")
    # The bound solid arc is on the full-size cloudy board; clear-day has a two-stop gradient.
    page('weather-cloudy')
    test_preview(cdp,tmp)
    print('FOCUS_OK | 14 pages x 6 widths, keyboard, session, thresholds, search, pagination, AgentHub workbench, reconnect, F4 file preview')


def main():
    E.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix='bench-focus-',ignore_cleanup_errors=True) as folder:
        tmp=Path(folder)
        os.environ['AGENT_BENCH_HOME']=str(tmp/'home')
        state=BenchBackendState(use_live_host=False,auto_weather=False,allow_geo_sync=False,is_capture=True)
        port=_pick_free_port()
        server=uvicorn.Server(uvicorn.Config(create_app(state),host='127.0.0.1',port=port,log_level='error',access_log=False))
        thread=threading.Thread(target=lambda:asyncio.run(server.serve(),loop_factory=asyncio.SelectorEventLoop),daemon=True)
        thread.start()
        try:
            wait(lambda:server.started)
            with browser(tmp,f'http://127.0.0.1:{port}/') as cdp:
                verify(cdp,state,tmp)
        finally:
            server.should_exit=True
            state.stop()
            thread.join(timeout=3)


if __name__=='__main__':
    main()
