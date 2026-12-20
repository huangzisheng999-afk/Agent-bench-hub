export async function benchmarkToolPermission(name, input) {
  return name.startsWith('mcp__benchmark__')
    ? { behavior: 'allow', updatedInput: input }
    : { behavior: 'deny', message: 'Standard benchmark mode permits benchmark MCP tools only.' };
}

export async function waitForBenchmark(query, { timeoutMs = 180000, pollMs = 250,
  now = Date.now, sleep = ms => new Promise(resolve => setTimeout(resolve, ms)) } = {}) {
  const deadline = now() + timeoutMs;
  let last = 'not listed';
  while (now() < deadline) {
    const servers = await query.mcpServerStatus();
    const server = servers.find(item => item.name === 'benchmark');
    last = server?.status ?? 'not listed';
    if (last === 'connected') return server;
    if (['failed', 'disabled', 'needs-auth'].includes(last)) {
      throw new Error(`Benchmark MCP startup failed: ${last}`);
    }
    await sleep(pollMs);
  }
  throw new Error(`Benchmark MCP was not ready before timeout (last status: ${last}); no task prompt was submitted.`);
}
