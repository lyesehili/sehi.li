#!/usr/bin/env bash
set -euo pipefail

root=$(cd -- "$(dirname -- "$0")/.." && pwd)
state=${AUDIENCE_STATE_DIR:-"$HOME/.local/state/agentconnect-audience"}
uvicorn=${AUDIENCE_UVICORN:-"$HOME/ubs-digital-assets/.venv/bin/uvicorn"}
tunnel=${AUDIENCE_CLOUDFLARED:-"$state/cloudflared"}

if [[ ! -r "$state/backend.env" || ! -x "$uvicorn" || ! -x "$tunnel" ]]; then
    printf 'The event needs backend.env and cloudflared in %s, and uvicorn at %s.\n' "$state" "$uvicorn" >&2
    exit 1
fi

if ! systemctl --user is-active --quiet agentconnect-audience-api; then
    systemd-run --user --unit=agentconnect-audience-api --working-directory="$root/agentconnect-demo" \
        --property="EnvironmentFile=$state/backend.env" --property=Restart=on-failure --property=UMask=0077 \
        --setenv="AUDIENCE_WEB_ROOT=$root/projects/AgentConnect" \
        --setenv="AUDIENCE_MAX_CONTRIBUTION=${AUDIENCE_MAX_CONTRIBUTION:-400}" \
        "$uvicorn" service:application --factory --host 127.0.0.1 --port 8087 --no-access-log
fi

if ! systemctl --user is-active --quiet agentconnect-audience-tunnel; then
    systemd-run --user --unit=agentconnect-audience-tunnel \
        "$tunnel" tunnel --no-autoupdate --protocol http2 --url http://127.0.0.1:8087
fi

publish_endpoint() {
    local url=$1 file=https://sehi.li/projects/AgentConnect/demo/event-endpoint.json
    local endpoint='repos/lyesehili/sehi.li/contents/projects/AgentConnect/demo/event-endpoint.json'
    local record sha current content

    current=$(curl -fsS --max-time 5 "$file?check=$(date +%s%N)" 2>/dev/null |
        python3 -c 'import json, sys; print(json.load(sys.stdin)["api"])' 2>/dev/null || true)
    [[ "$current" == "$url" ]] && return 0

    record=$(gh api "$endpoint?ref=main")
    read -r sha current < <(printf '%s' "$record" | python3 -c '
import base64, json, sys
record = json.load(sys.stdin)
print(record["sha"], json.loads(base64.b64decode(record["content"]))["api"])
')
    if [[ "$current" != "$url" ]]; then
        content=$(printf '{"api":"%s"}\n' "$url" | base64 -w0)
        gh api --method PUT "$endpoint" -f branch=main -f sha="$sha" \
            -f message='Update the AgentConnect event endpoint' -f content="$content" --silent
    fi

    for attempt in {1..25}; do
        current=$(curl -fsS --max-time 4 "$file?check=$(date +%s%N)" 2>/dev/null |
            python3 -c 'import json, sys; print(json.load(sys.stdin)["api"])' 2>/dev/null || true)
        [[ "$current" == "$url" ]] && return 0
        sleep 2
    done
    printf 'GitHub Pages has not published the new demo endpoint yet. Run this command again to check.\n' >&2
    return 1
}

resolve=()
previous_url=
for attempt in {1..40}; do
    invocation=$(systemctl --user show agentconnect-audience-tunnel --property=InvocationID --value)
    if [[ -n "$invocation" ]]; then
        url=$(journalctl --user "_SYSTEMD_INVOCATION_ID=$invocation" --quiet --no-pager -o cat |
            sed -nE 's/.*(https:\/\/[a-z0-9-]+\.trycloudflare\.com).*/\1/p' | tail -1)
        if [[ "$url" != "$previous_url" ]]; then
            previous_url=$url
            resolve=()
        fi
        if [[ -n "$url" && ${#resolve[@]} -eq 0 ]]; then
            host=${url#https://}
            # Retry DNS while a new tunnel propagates and WSL has a cached negative answer.
            if ! getent ahostsv4 "$host" >/dev/null; then
                ip=$(curl -fsS --max-time 4 "https://dns.google/resolve?name=$host&type=A" |
                    python3 -c 'import json, sys; print(next((a["data"] for a in json.load(sys.stdin).get("Answer", []) if a["type"] == 1), ""))' || true)
                if [[ -n "$ip" ]]; then resolve=(--resolve "$host:443:$ip"); fi
            fi
        fi
        if [[ -n "$url" ]] && curl "${resolve[@]}" -fsS --max-time 3 "$url/v1/state" 2>/dev/null |
                python3 -c 'import json, sys; s=json.load(sys.stdin); sys.exit(not (s.get("online") and s.get("chainId") == 421614))' 2>/dev/null &&
                curl "${resolve[@]}" -fsS --max-time 3 "$url/projects/AgentConnect/demo/" >/dev/null 2>&1; then
            publish_endpoint "$url"
            route=https://sehi.li/projects/AgentConnect/demo
            printf 'Presenter  %s/presenter/\nAudience   %s/\n' "$route" "$route"
            printf 'Open a fresh session in the presenter. Guests can use the audience page as shown on the slides.\n'
            exit 0
        fi
    fi
    sleep 1
done

printf 'The demo did not become ready. Check these logs:\n' >&2
printf 'journalctl --user -u agentconnect-audience-api -u agentconnect-audience-tunnel -n 35\n' >&2
exit 1
