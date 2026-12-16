// Starts the humiwell-reels GitHub workflows on time (see wrangler.toml for why).
const REPO = "humiwell/humiwell-reels";

// Which workflows are due at this quarter-hour (UTC). The Cloudflare timer fires at :00, :15, :30 and :45.
export function due(when) {
  const m = when.getUTCMinutes(), h = when.getUTCHours();
  const q = m - (m % 15);
  // Instagram, YouTube Shorts, TikTok, LinkedIn, X and Pinterest all start on the same tick, so a post due at 11:45 goes out on
  // every platform at 11:45. Each robot only acts when something is due, so the other runs do nothing.
  const jobs = ["reels.yml", "shorts.yml", "tiktok.yml", "linkedin.yml", "x.yml", "pinterest.yml"];
  if (h === 6 && q === 45) jobs.push("dashboard.yml"); // dashboard data: daily 06:45 UTC
  return jobs;
}

// Sajjad's personal LinkedIn robot (humiwell/linkedin-poster) posts weekdays at 12:00 UK.
// Start it Mon-Fri at :00 and :30 past 11-14 UTC: covers 12:00 UK in winter and summer, with retries.
// If its post_time in config.yml changes, change this window too.
const POSTER_REPO = "humiwell/linkedin-poster";
export function posterDue(when) {
  const d = when.getUTCDay(), h = when.getUTCHours(), m = when.getUTCMinutes();
  const q = m - (m % 15);
  return d >= 1 && d <= 5 && h >= 11 && h <= 14 && (q === 0 || q === 30);
}

export async function dispatch(file, token, fetcher = fetch, repo = REPO) {
  const r = await fetcher(`https://api.github.com/repos/${repo}/actions/workflows/${file}/dispatches`, {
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
  if (r.status >= 400) {
    let msg = "";
    try { msg = (await r.text()).slice(0, 200); } catch (e) { msg = String(e); }
    console.error(`humiwell-clock: GitHub said ${r.status}: ${msg}`);
  }
  return r.status;
}

// Shape of the key only (never the key): length, prefix, and whether it has spaces or line breaks.
export function keyShape(t) {
  return `length ${t.length}, starts github_pat_: ${t.startsWith("github_pat_")}, whitespace: ${/\s/.test(t)}`;
}

export default {
  async scheduled(event, env) {
    // trim() also drops the invisible byte-order mark Windows PowerShell adds when a secret is piped in.
    const token = (env.GH_DISPATCH_TOKEN || "").trim();
    if (!token) {
      console.error("humiwell-clock: GH_DISPATCH_TOKEN is not set, nothing started");
      return;
    }
    if (!token.startsWith("github_pat_")) console.error(`humiwell-clock: key looks wrong (${keyShape(token)})`);
    for (const file of due(new Date(event.scheduledTime))) {
      let status;
      try { status = await dispatch(file, token); } catch (e) { status = String(e); }
      const ok = status === 200 || status === 204;
      (ok ? console.log : console.error)(`humiwell-clock: ${file} -> ${status}`);
    }
    if (posterDue(new Date(event.scheduledTime))) {
      let status;
      try { status = await dispatch("robot.yml", token, fetch, POSTER_REPO); } catch (e) { status = String(e); }
      const ok = status === 200 || status === 204;
      (ok ? console.log : console.error)(`humiwell-clock: linkedin-poster robot.yml -> ${status}`);
    }
  },
  async fetch() {
    return new Response("Humiwell clock: starts the humiwell-reels robots every 15 minutes.\n");
  },
};
