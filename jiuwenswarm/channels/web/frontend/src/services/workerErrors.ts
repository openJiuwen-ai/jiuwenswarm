// Front-observed interruptions. A failed request alone says nothing about Worker liveness.
export const WORKER_INTERRUPTION_CODES = new Set([
  'WORKER_CLOSED',
  'WORKER_UNSTABLE',
  'WORKER_UNRESPONSIVE',
  'WORKER_STARTUP_TIMEOUT',
  'IPC_DISCONNECTED',
  'IPC_SEND_FAILED',
  'IPC_HEARTBEAT_TIMEOUT',
  'STREAM_RECOVERY_FAILED',
]);

export function isWorkerInterruption(code: unknown): boolean {
  return typeof code === 'string' && WORKER_INTERRUPTION_CODES.has(code);
}
