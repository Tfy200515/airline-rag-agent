import { NextRequest, NextResponse } from "next/server";

const BACKEND_URL = process.env.BACKEND_URL || "http://localhost:8000";

type RouteContext = { params: Promise<{ id: string }> };

function bearer(request: NextRequest): string | null {
  const accessToken = request.cookies.get("access_token")?.value;
  return accessToken ? `Bearer ${accessToken}` : null;
}

export async function GET(request: NextRequest, context: RouteContext) {
  const authorization = bearer(request);
  if (!authorization) {
    return NextResponse.json({ detail: "Not authenticated" }, { status: 401 });
  }

  const { id } = await context.params;

  try {
    const response = await fetch(
      `${BACKEND_URL}/api/v1/knowledge-bases/${id}/files`,
      {
        headers: { Authorization: authorization },
        cache: "no-store",
      },
    );

    const body = await response
      .json()
      .catch(() => ({ detail: "Failed to list files" }));

    return NextResponse.json(body, { status: response.status });
  } catch {
    return NextResponse.json({ detail: "Internal server error" }, { status: 500 });
  }
}

export async function POST(request: NextRequest, context: RouteContext) {
  const authorization = bearer(request);
  if (!authorization) {
    return NextResponse.json({ detail: "Not authenticated" }, { status: 401 });
  }

  const { id } = await context.params;

  try {
    const payload = await request.json();
    const response = await fetch(
      `${BACKEND_URL}/api/v1/knowledge-bases/${id}/files`,
      {
        method: "POST",
        headers: {
          Authorization: authorization,
          "Content-Type": "application/json",
        },
        body: JSON.stringify(payload),
        cache: "no-store",
      },
    );

    const body = await response
      .json()
      .catch(() => ({ detail: "Failed to move files" }));

    return NextResponse.json(body, { status: response.status });
  } catch {
    return NextResponse.json({ detail: "Internal server error" }, { status: 500 });
  }
}
