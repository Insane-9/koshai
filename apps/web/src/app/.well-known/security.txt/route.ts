import { getBackendUrl } from "@/lib/backend-url";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(): Promise<Response> {
  try {
    const upstream = await fetch(`${getBackendUrl()}/.well-known/security.txt`, { cache: "no-store" });
    return new Response(upstream.body, {
      status: upstream.status,
      headers: { "content-type": upstream.headers.get("content-type") ?? "text/plain; charset=utf-8" },
    });
  } catch {
    return new Response("Contact: mailto:security@koshai.example\n", {
      status: 200,
      headers: { "content-type": "text/plain; charset=utf-8" },
    });
  }
}
