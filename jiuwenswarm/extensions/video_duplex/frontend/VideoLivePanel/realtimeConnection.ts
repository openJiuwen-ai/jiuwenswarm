/** Raw frame transport. Model readiness and protocol state belong to the provider. */
export interface RealtimeTransportCallbacks {
  onOpen: () => void;
  onFrame: (frame: unknown) => void;
  onError: () => void;
  onClose: (event: { code: number; reason: string }) => void;
}

export class RealtimeConnection {
  private socket: WebSocket | null = null;

  get isOpen(): boolean { return this.socket?.readyState === WebSocket.OPEN; }
  get readyState(): number | undefined { return this.socket?.readyState; }

  connect(url: string, callbacks: RealtimeTransportCallbacks): void {
    this.close();
    const socket = new WebSocket(url);
    this.socket = socket;
    socket.onopen = () => { if (this.socket === socket) callbacks.onOpen(); };
    socket.onmessage = ({data}) => { if (this.socket === socket) callbacks.onFrame(data); };
    socket.onerror = () => { if (this.socket === socket) callbacks.onError(); };
    socket.onclose = event => {
      if (this.socket !== socket) return;
      this.socket = null;
      callbacks.onClose(event);
    };
  }

  sendFrame(frame: Parameters<WebSocket['send']>[0]): { sent: boolean; error?: unknown } {
    if (!this.isOpen) return { sent: false, error: new Error('WebSocket is not open') };
    try {
      this.socket!.send(frame);
      return { sent: true };
    } catch (error) {
      return { sent: false, error };
    }
  }

  close(graceMs = 0, isAcknowledged?: (frame: unknown) => boolean): void {
    const socket = this.socket;
    this.socket = null;
    if (!socket) return;
    const close = () => socket.close(1000, 'client stop');
    if (!graceMs || socket.readyState !== WebSocket.OPEN) {
      close();
      return;
    }
    // Bounded transport draining, independent of durable task/card lifetimes.
    const timer = window.setTimeout(close, graceMs);
    socket.onmessage = ({data}) => {
      if (isAcknowledged?.(data)) {
        window.clearTimeout(timer);
        close();
      }
    };
    socket.onclose = () => window.clearTimeout(timer);
    socket.onerror = () => { window.clearTimeout(timer); close(); };
  }
}
