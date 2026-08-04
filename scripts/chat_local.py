"""
Chat with SRE Agent locally via the platform's Thread API.
Same REST API the portal web UI uses:
  1. POST /api/v1/threads  (create thread with startMessage)
  2. POST /api/v1/threads/{id}/messages  (send follow-up messages)
  3. GET  /api/v1/threads/{id}/messages  (poll for agent responses)

Auth: Azure AD token with platform audience (59f0a04a-...).
"""
import json
import subprocess
import sys
import time
import urllib.request
import urllib.error

PLATFORM_URL = "https://<AGENT_ENDPOINT_HOST>"
PLATFORM_AUDIENCE = "59f0a04a-b322-4310-adc9-39ac41e9631e"


def get_token():
    result = subprocess.run(
        f"az account get-access-token --resource {PLATFORM_AUDIENCE} --query accessToken -o tsv",
        capture_output=True, text=True, shell=True,
    )
    token = result.stdout.strip()
    if not token.startswith("eyJ"):
        print(f"Failed to get token: {result.stderr}")
        sys.exit(1)
    return token


def api(method, path, token, body=None):
    """Make an authenticated request to the platform API."""
    url = f"{PLATFORM_URL}{path}"
    data = json.dumps(body).encode() if body else None
    req = urllib.request.Request(
        url, data=data,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method=method,
    )
    try:
        resp = urllib.request.urlopen(req, timeout=30)
        raw = resp.read().decode()
        return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try:
            return e.code, json.loads(raw)
        except json.JSONDecodeError:
            return e.code, raw[:500]


def main():
    msg = " ".join(sys.argv[1:]) if len(sys.argv) > 1 else "Hello! Please confirm the SRE orchestrator is working. Reply briefly."

    print("=" * 60)
    print("SRE Agent — Local Chat via Thread API")
    print(f"Message: {msg}")
    print("=" * 60)

    # Step 1: Get token
    print("\n[1] Getting Azure AD token...")
    token = get_token()
    print(f"    Token obtained (length={len(token)})")

    # Step 2: Create a thread with startMessage
    print("\n[2] Creating thread...")
    status, data = api("POST", "/api/v1/threads", token, {
        "startMessage": {
            "text": msg,
            "userId": "local-test-user",
            "displayName": "Local Tester",
        },
    })
    print(f"    Status: {status}")

    if status not in (200, 201):
        print(f"    FAILED: {json.dumps(data, indent=2)[:500]}")
        sys.exit(1)

    thread_id = data.get("id") or data.get("threadId")
    print(f"    Thread ID: {thread_id}")
    print(f"    Thread data: {json.dumps(data, indent=2)[:300]}")

    if not thread_id:
        print("    FATAL: No thread ID in response")
        sys.exit(1)

    # Step 3: Poll for agent response
    print("\n[3] Polling for agent response...")
    max_polls = 120  # 10 minutes at 5s intervals
    seen_ids = set()

    for attempt in range(max_polls):
        time.sleep(5)
        status, data = api(
            "GET",
            f"/api/v1/threads/{thread_id}/messages?skip=0&top=50&orderby=timestamp",
            token,
        )

        if status != 200:
            print(f"    Poll {attempt+1}: HTTP {status}")
            continue

        messages = data.get("value", data) if isinstance(data, dict) else data
        if not isinstance(messages, list):
            messages = []

        thread_state = data.get("state", "") if isinstance(data, dict) else ""

        # Filter for agent responses we haven't seen
        new_agent_msgs = []
        for m in messages:
            mid = m.get("id", "")
            role = (m.get("role") or m.get("author", {}).get("role", "")).lower()
            if mid not in seen_ids and role not in ("user", ""):
                seen_ids.add(mid)
                new_agent_msgs.append(m)
            elif mid not in seen_ids:
                seen_ids.add(mid)  # track user messages too

        if new_agent_msgs:
            for m in new_agent_msgs:
                role = m.get("role") or m.get("author", {}).get("role", "unknown")
                text = m.get("text", m.get("content", "(no text)"))
                agent = m.get("agent", m.get("author", {}).get("displayName", ""))
                msg_type = m.get("messageType", "")
                if msg_type == "Reasoning":
                    print(f"\n    [thinking] {text[:500]}")
                elif m.get("azCliExecution"):
                    cmd = m["azCliExecution"].get("command", "")
                    exec_status = m["azCliExecution"].get("status", "")
                    print(f"\n    [tool] az CLI: {cmd[:200]} ({exec_status})")
                elif text:
                    print(f"\n    [{role}]{' ('+agent+')' if agent else ''}: {text[:1000]}")

            # Check if agent is done
            if thread_state == "Idle":
                print(f"\n    [Thread state: Idle - complete after {(attempt+1)*5}s]")
                break
        else:
            dots = "." * ((attempt % 3) + 1)
            state_info = f" (state={thread_state})" if thread_state else ""
            print(f"    Poll {attempt+1}/{max_polls}: Waiting{dots}{state_info}   ", end="\r")
    else:
        print(f"\n    TIMEOUT: No agent response after {max_polls*5}s")
        # Print all messages we did get
        print(f"    Total messages seen: {len(seen_ids)}")

    # Step 4: Optional — send a follow-up message
    # Uncomment to test multi-turn:
    # status, data = api("POST", f"/api/v1/threads/{thread_id}/messages", token, {
    #     "text": "What agents are available?",
    #     "role": "User",
    #     "displayName": "Local Tester",
    #     "userId": "local-test-user",
    # })
    # print(f"\n[4] Follow-up: {status}")

    print("\n" + "=" * 60)
    print(f"Thread URL: {PLATFORM_URL}/#/threads/{thread_id}")
    print("=" * 60)


if __name__ == "__main__":
    main()
