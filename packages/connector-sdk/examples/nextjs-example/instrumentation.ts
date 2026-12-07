// Next.js calls this automatically once per server process, before any
// request is handled. See https://nextjs.org/docs/app/guides/instrumentation
export async function register() {
  const { startRankSeoConnector } = await import("./lib/rankseo");
  await startRankSeoConnector();
}
