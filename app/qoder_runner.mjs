import fs from 'node:fs';
import path from 'node:path';
const resources = path.join(path.dirname(process.execPath),'resources');
import { pathToFileURL } from 'node:url';
import { waitForBenchmark, benchmarkToolPermission } from './qoder_readiness.mjs';

const [promptPath, configPath, sessionId, noTools] = process.argv.slice(2);
const sdk = await import(pathToFileURL(path.join(resources,'app.asar/node_modules/@qoder-ai/qoder-agent-sdk/dist/index.js')).href);
const settings = JSON.parse(fs.readFileSync(configPath, 'utf8'));
const benchmarkMcp = process.env.AGENT_BENCH_MCP_CONFIG
  ? JSON.parse(fs.readFileSync(process.env.AGENT_BENCH_MCP_CONFIG, 'utf8')).mcpServers : null;
// Hold at a run boundary during an authorized application repair.
const maintenanceFile = new URL('./data/maintenance-pause.json', import.meta.url);
while (fs.existsSync(maintenanceFile) && process.env.AGENT_BENCH_PREFLIGHT_ONLY !== '1') {
  await new Promise(resolve => setTimeout(resolve, 500));
}
let releasePrompt;
const promptGate = new Promise(resolve => { releasePrompt = resolve; });
const taskPrompt = fs.readFileSync(promptPath, 'utf8');
const query = sdk.query({
  // Streaming input lets the MCP handshake finish before the first model request.
  prompt: benchmarkMcp ? (async function* () {
    if (await promptGate) yield { type: 'user', message: { role: 'user',
      content: [{ type: 'text', text: taskPrompt }] }, parent_tool_use_id: null };
  })() : taskPrompt,
  options: {
    cwd: process.cwd(), auth: sdk.qodercliAuth(),
    model: 'opencode-go/deepseek-v4.1-flash',
    pathToQoderCLIExecutable: path.join(resources,'app.asar.unpacked/node_modules/@qoder-ai/qoder-agent-sdk/dist/_worker/qoder-worker-runtime.obf.mjs'),
    executable: process.env.AGENT_BENCH_NODE_EXE || 'node', env: { ...process.env, QODER_SDK_CUSTOM_BASE_URL_BYOK: '1' },
    settings, settingSources: ['user', 'project', 'local'], sessionId,
    extraHeaders: { 'x-opencode-session': sessionId, 'User-Agent': 'qoder-agent-bench/1.0' },
    // The scoped callback authorizes only the offline simulator. Auto mode's
    // content classifier can mistake its fictional login fixtures for live credentials.
    permissionMode: benchmarkMcp ? 'default' : 'auto', ...(noTools === 'true' ? { tools: [] } : {}),
    ...(benchmarkMcp ? {
      mcpServers: benchmarkMcp, strictMcpConfig: true, tools: [],
      // An omitted maxTurns uses the SDK's unbounded default.
      settingSources: [],
      canUseTool: benchmarkToolPermission,
    } : {}),
    stderr: text => process.stderr.write(text),
  },
});
let completed = false;
try {
  if (benchmarkMcp) {
    await query.initializationResult();
    const server = await waitForBenchmark(query);
    console.log(JSON.stringify({ type: 'benchmark_ready', server: server.name, status: server.status }));
  }
  const preflightOnly = process.env.AGENT_BENCH_PREFLIGHT_ONLY === '1';
  releasePrompt(!preflightOnly);
  if (preflightOnly) completed = true;
  else for await (const message of query) {
    console.log(JSON.stringify(message));
    if (message.type === 'result') {
      completed = true;
      if (message.is_error || message.subtype !== 'success') process.exitCode = 1;
    }
  }
  if (!completed) process.exitCode = 1;
} catch (error) {
  console.error(`BENCH_INFRASTRUCTURE_ERROR: ${error.message}`);
  process.exitCode = 1;
} finally { releasePrompt(false); await query.close(); }
