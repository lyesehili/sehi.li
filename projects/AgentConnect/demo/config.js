// Public routing only. Keep RPC, relayer and presenter credentials on the server.
const local = ["localhost", "127.0.0.1"].includes(location.hostname);
export const apiBase = local ? `http://${location.hostname}:8088` : "https://hash-internet-attributes-sixth.trycloudflare.com";
