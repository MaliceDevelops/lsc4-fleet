import type { BatchRow, FleetEvent, WorkerRow, WorkersView } from '../shared/api-types.js';

import { routeOrder } from '../shared/routing.js';

function status(row: WorkerRow): BatchRow['status'] {
  if (row.returned || row.state === 'released') return 'Released';
  if (row.state === 'exact') return 'Exact';
  if (row.state === 'missed') return 'Miss';
  if (row.state === 'error') return 'Retry';
  if (row.state === 'stopped') return 'Stopped';
  if (row.state === 'handoff') return 'Handoff';
  if (row.state === 'running') return 'Active';
  return 'Queued';
}

export function fleetRows(workers: WorkersView, sampledAt: number): BatchRow[] {
  return workers.rows.map(row => {
    const path = row.path ?? [];
    const plan = routeOrder(row.agent, row.route);
    const end = row.state === 'running' ? workers.now : row.last;
    const seconds = row.secs ?? (row.start != null && end != null ? Math.max(0, end - row.start) : null);
    return {
      workerRow: row,
      agent: row.agent, batch: row.batch, addr: row.addr, size: row.bytes, started: row.started ?? null, status: status(row),
      why: row.state === 'error' ? 'Waiting to retry' : row.state === 'stopped' ? 'Worker stopped'
        : plan.length > 1 ? 'Planned route · ' + plan.join(' → ') : '',
      model: row.actor ?? path.at(-1) ?? row.route?.first ?? row.agent,
      turns: row.replies ?? 0, runs: row.compiles ?? 0, score: row.best?.join('/') ?? '',
      seconds, sampledAt, path, diff: [], pr: row.pr ?? null,
      pushed: row.pushed, draft: row.draft, final: row.final, settled: row.settled,
    };
  });
}

export function fleetEvents(workers: WorkersView): FleetEvent[] {
  const events: FleetEvent[] = [];
  for (const agent of workers.agents) {
    if (!agent.activity) continue;
    const [message, time] = agent.activity;
    events.push([time, agent.batch ?? 0, '', agent.name, message]);
  }
  for (const row of workers.rows) {
    const actor = row.actor ?? row.path?.at(-1) ?? row.agent;
    if (row.last && (row.state === 'exact' || row.state === 'missed' || row.state === 'error')) {
      const message = row.state === 'exact' ? 'Exact match' : row.state === 'missed' ? 'Finished without a match' : 'Worker error';
      events.push([row.last, row.batch, row.addr, actor, message]);
    }
    if (row.start) events.push([row.start, row.batch, row.addr, actor, actor === row.agent ? 'Started work' : `Routed from ${row.agent}`]);
  }
  return events.sort((a, b) => b[0] - a[0]).slice(0, 50);
}
