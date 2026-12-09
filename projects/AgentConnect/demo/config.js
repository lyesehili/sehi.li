// GitHub Pages uses the published API URL. The event server serves pages and API together.
const splitLocal = ["localhost", "127.0.0.1"].includes(location.hostname) && location.port === "8000";
export const apiBase = splitLocal ? `http://${location.hostname}:8088`
  : ["sehi.li", "www.sehi.li"].includes(location.hostname) ? "https://ralph-benchmark-police-applicant.trycloudflare.com"
  : location.origin;
