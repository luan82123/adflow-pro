export interface BundledWorker {
  fetch(request: Request, env?: unknown, ctx?: unknown): Promise<Response>;
}

declare const worker: BundledWorker;
export default worker;
