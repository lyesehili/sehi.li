// Pages discovers the running backend. Direct local development keeps its existing origin.
const onPages = ["sehi.li", "www.sehi.li"].includes(location.hostname);
const splitLocal = ["localhost", "127.0.0.1"].includes(location.hostname) && location.port === "8000";
let discovery;
let retryAfter = 0;

export async function getApiBase(signal) {
  if (!onPages) return splitLocal ? `http://${location.hostname}:8088` : location.origin;
  if (!discovery && Date.now() < retryAfter) throw new Error("Waiting for the demo backend.");
  discovery ??= fetch(new URL(`./event-endpoint.json?now=${Date.now()}`, import.meta.url), {
    cache: "no-store", credentials: "omit", redirect: "error", signal,
  }).then(async response => {
    if (!response.ok) throw new Error("Could not find the demo backend.");
    const {api} = await response.json();
    if (typeof api !== "string" || !/^https:\/\/[a-z0-9-]+\.trycloudflare\.com$/.test(api)) {
      throw new Error("The demo backend address is invalid.");
    }
    return api;
  }).catch(error => {
    forgetApiBase();
    throw error;
  });
  return discovery;
}

export function forgetApiBase() {
  discovery = undefined;
  retryAfter = Date.now() + 3000;
}
