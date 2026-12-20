"""Exercise the actual standalone server against disposable state and in-process stubs."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from superagent_bridge import DEFAULT_CONFIG, SuperagentBridge

SMOKE = r"""
import {pathToFileURL} from 'node:url';
import {join} from 'node:path';
import {writeFile} from 'node:fs/promises';
const [root, tmp] = process.argv.slice(1);
const load = (file) => import(pathToFileURL(join(root, 'dist', file)));
const {ConfigSchema} = await load('config.js');
const {Runtime} = await load('runtime.js');
const {startServer} = await load('server.js');
const type = {type:'module',module:join(root,'examples','custom-agent.mjs')};
const config = ConfigSchema.parse({
  stateDir:join(tmp,'state'), master:type, worker:type, policy:{allowedUsers:['test-user']},
  execution:{root:join(tmp,'work')},server:{port:0,tokenEnv:'BENCH_SUPERAGENT_TEST_TOKEN'},
});
const runtime = await Runtime.create(config, {
  master:{decide(){throw Error('Unintended dispatch')}},
  worker:{run(){throw Error('Unintended execution')}},
});
const now = new Date().toISOString();
runtime.store.tickets.save({
  id:'isolated-real-api', title:'Actual management API smoke', createdAt:now, updatedAt:now,
  assignments:[{id:'mock-assignment',state:'ended',createdAt:now,startedAt:now,endedAt:now,
    report:{state:'ready',summary:'Stub output inspected.',at:now}}],
  ended:{at:now,by:'executor',outcome:'completed'}, inputs:[],undelivered:[],
  channels:[{source:'manual',thread:'isolated',address:{}}],origin:{triggerId:'fixture',triggerIds:['fixture']},
});
runtime.store.set('worker-route','isolated-real-api',{ticketId:'isolated-real-api',workerId:'default',revision:1});
const server = await startServer(runtime);
await writeFile(join(tmp,'config.json'), JSON.stringify({
  server:{port:server.address().port,tokenEnv:config.server.tokenEnv},stateDir:config.stateDir,
}));
console.log('READY');
process.stdin.resume();
process.stdin.once('data', async () => {
  server.close();
  await runtime.close();
  process.stdin.pause();
});
"""


def main():
    with TemporaryDirectory(prefix='bench-superagent-isolated-') as temp:
        path = Path(temp)
        env = dict(os.environ, BENCH_SUPERAGENT_TEST_TOKEN='standalone-fixture-secret')
        with subprocess.Popen(['node','--input-type=module','-e',SMOKE,str(DEFAULT_CONFIG.parent),temp],
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,encoding='utf-8',env=env,
                creationflags=subprocess.CREATE_NO_WINDOW) as child:
            try:
                assert child.stdout.readline().strip() == 'READY', child.stderr.read()
                os.environ['BENCH_SUPERAGENT_TEST_TOKEN'] = env['BENCH_SUPERAGENT_TEST_TOKEN']
                os.environ['AGENT_BENCH_HOME'] = str(path/'bench-home')
                from backend_server import BenchBackendState, create_app
                from fastapi.testclient import TestClient
                state = BenchBackendState(use_live_host=False, auto_weather=False, allow_geo_sync=False)
                try:
                    state.superagent = SuperagentBridge(path/'config.json')
                    with TestClient(create_app(state), base_url='http://127.0.0.1:61234') as client:
                        response = client.get('/api/collaboration', headers={'X-Bench-Collaboration':'1'})
                        assert response.status_code == 200
                        snap = response.json()
                        assert snap['mode'] == 'live'
                        assert snap['data']['workers']
                finally:
                    state.stop()
                assert snap['connection'] == 'connected', snap
                assert snap['data']['counts']['ended'] == 1
                assert snap['data']['tickets'][0]['id'] == 'isolated-real-api'
                assert snap['data']['tickets'][0]['worker']
                assert snap['data']['tickets'][0]['events'][1]['text'] == 'Stub output inspected.'
                assert env['BENCH_SUPERAGENT_TEST_TOKEN'] not in json.dumps(snap)
            finally:
                if child.poll() is None:
                    child.communicate('close\n',timeout=10)
        assert child.returncode == 0, child.returncode
    print('REAL_SUPERAGENT_API_OK: loopback auth, actual Runtime/store/server, isolated complete ticket + roster, no Agent execution')


if __name__ == '__main__':
    main()

