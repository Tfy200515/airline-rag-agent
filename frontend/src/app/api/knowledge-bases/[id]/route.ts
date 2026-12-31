import { NextRequest, NextResponse } from "next/server";

const BACKEND_URL = process.env.BACKEND_URL || "http://localhost:8000";

type RouteContext = { params: Promise<{ id: string }> };

function bearer(request: NextRequest): string | null {
  const accessToken = request.cookies.get("access_token")?.value;
  return accessToken ? `Bearer ${accessToken}` : null;
}

export async function PATCH(request: NextRequest, context: RouteContext) {
  const authorization = bearer(request);
  if (!authorization) {
    return NextResponse.json({ detail: "Not authenticated" }, { status: 401 });
  }

  const { id } = await context.params;

  try {
    const payload = await request.json();
    const response = await fetch(
      `${BACKEND_URL}/api/v1/knowledge-bases/${id}`,
      {
        method: "PATCH",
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
      .catch(() => ({ detail: "Failed to update knowledge base" }));

    return NextResponse.json(body, { status: response.status });
  } catch {
    return NextResponse.json({ detail: "Internal server error" }, { status: 500 });
  }
}

export async function DELETE(request: NextRequest, context: RouteContext) {
  const authorization = bearer(request);
  if (!authorization) {
    return NextResponse.json({ detail: "Not authenticated" }, { status: 401 });
  }

  const { id } = await context.params;

  try {
    const response = await fetch(
      `${BACKEND_URL}/api/v1/knowledge-bases/${id}`,
      {
        method: "DELETE",
        headers: { Authorization: authorization },
        cache: "no-store",
      },
    );

    if (response.status === 204) {
      return new NextResponse(null, { status: 204 });
    }

    const body = await response
      .json()
      .catch(() => ({ detail: "Failed to delete knowledge base" }));

    return NextResponse.json(body, { status: response.status });
  } catch {
    return NextResponse.json({ detail: "Internal server error" }, { status: 500 });
  }
}
