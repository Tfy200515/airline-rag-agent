import { NextRequest, NextResponse } from "next/server";

const BACKEND_URL = process.env.BACKEND_URL || "http://localhost:8000";

function bearer(request: NextRequest): string | null {
  const accessToken = request.cookies.get("access_token")?.value;
  return accessToken ? `Bearer ${accessToken}` : null;
}

export async function GET(request: NextRequest) {
  const authorization = bearer(request);
  if (!authorization) {
    return NextResponse.json({ detail: "Not authenticated" }, { status: 401 });
  }

  try {
    const response = await fetch(`${BACKEND_URL}/api/v1/knowledge-bases`, {
      headers: { Authorization: authorization },
      cache: "no-store",
    });

    const body = await response
      .json()
      .catch(() => ({ detail: "Failed to list knowledge bases" }));

    return NextResponse.json(body, { status: response.status });
  } catch {
    return NextResponse.json({ detail: "Internal server error" }, { status: 500 });
  }
}

export async function POST(request: NextRequest) {
  const authorization = bearer(request);
  if (!authorization) {
    return NextResponse.json({ detail: "Not authenticated" }, { status: 401 });
  }

  try {
    const payload = await request.json();
    const response = await fetch(`${BACKEND_URL}/api/v1/knowledge-bases`, {
      method: "POST",
      headers: {
        Authorization: authorization,
        "Content-Type": "application/json",
      },
      body: JSON.stringify(payload),
      cache: "no-store",
    });

    const body = await response
      .json()
      .catch(() => ({ detail: "Failed to create knowledge base" }));

    return NextResponse.json(body, { status: response.status });
  } catch {
    return NextResponse.json({ detail: "Internal server error" }, { status: 500 });
  }
}
