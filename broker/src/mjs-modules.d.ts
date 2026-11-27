declare module "*.mjs" {
  const worker: {
    fetch(request: Request, env?: unknown, ctx?: unknown): Promise<Response>;
  };
  export default worker;
}
