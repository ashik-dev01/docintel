/**
 * Backend proxy (Backend-for-Frontend pattern).
 * Forwards /api/v1/* to the FastAPI service, streams request and response bodies
 * (large uploads are not buffered) and injects the API key from server env.
 */
import type { NextRequest } from "next/server";

const BACKEND = process.env.BACKEND_URL ?? "http://localhost:8000";
const API_KEY = process.env.DOCINTEL_API_KEY;

export const dynamic = "force-dynamic";

async function proxy(req: NextRequest, ctx: { params: Promise<{ path: string[] }> }): Promise<Response> {
  const { path } = await ctx.params;
  const target = `${BACKEND}/api/v1/${path.map(encodeURIComponent).join("/")}${req.nextUrl.search}`;

  const headers = new Headers();
  const contentType = req.headers.get("content-type");
  if (contentType) headers.set("content-type", contentType);
  if (API_KEY) headers.set("x-api-key", API_KEY);
  headers.set("x-request-id", crypto.randomUUID().slice(0, 12));

  const hasBody = !["GET", "HEAD"].includes(req.method);
  const upstream = await fetch(target, {
    method: req.method,
    headers,
    body: hasBody ? req.body : undefined,
    // @ts-expect-error - required by Node fetch when streaming a request body
    duplex: hasBody ? "half" : undefined,
    cache: "no-store",
  });

  const out = new Headers();
  for (const h of ["content-type", "content-disposition", "x-request-id"]) {
    const v = upstream.headers.get(h);
    if (v) out.set(h, v);
  }
  return new Response(upstream.body, { status: upstream.status, headers: out });
}

export { proxy as GET, proxy as POST, proxy as PATCH, proxy as DELETE };
