// Starts the humiwell-reels GitHub workflows on time (see wrangler.toml for why).
const REPO = "humiwell/humiwell-reels";

// Which workflows are due at this quarter-hour (UTC). The Cloudflare timer fires at :00, :15, :30 and :45.
export function due(when) {
  const m = when.getUTCMinutes(), h = when.getUTCHours();
  const q = m - (m % 15);
  const jobs = ["reels.yml"];                        // Instagram robot: every 15 minutes
  if (q === 15) jobs.push("shorts.yml");             // YouTube Shorts robot: hourly
  if (h === 6 && q === 45) jobs.push("dashboard.yml"); // dashboard data: daily 06:45 UTC
  return jobs;
}

export async function dispatch(file, token, fetcher = fetch) {
  const r = await fetcher(`https://api.github.com/repos/${REPO}/actions/workflows/${file}/dispatches`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
      "User-Agent": "humiwell-clock",
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ ref: "main" }),
  });
  return r.status;
}

export default {
  async scheduled(event, env) {
    if (!env.GH_DISPATCH_TOKEN) {
      console.error("humiwell-clock: GH_DISPATCH_TOKEN is not set, nothing started");
      return;
    }
    for (const file of due(new Date(event.scheduledTime))) {
      let status;
      try { status = await dispatch(file, env.GH_DISPATCH_TOKEN); } catch (e) { status = String(e); }
      const ok = status === 200 || status === 204;
      (ok ? console.log : console.error)(`humiwell-clock: ${file} -> ${status}`);
    }
  },
  async fetch() {
    return new Response("Humiwell clock: starts the humiwell-reels robots every 15 minutes.\n");
  },
};
