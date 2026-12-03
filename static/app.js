// show that a scan is running, and block double clicks (which would use more quota)
document.getElementById("scan-form").addEventListener("submit", () => {
  const button = document.getElementById("scan-button");
  button.disabled = true;
  button.textContent = "Scanning…";
});
// switch between dark and light, and remember the choice
document.getElementById("theme-toggle").addEventListener("click", () => {
  const root = document.documentElement;
  const next = root.dataset.theme === "dark" ? "light" : "dark";
  root.dataset.theme = next;
  try {
    localStorage.setItem("theme", next);
  } catch (e) {} // storage may be blocked
});
// ---------- whole-site scan with progress bar ----------
const siteButton = document.getElementById("site-button");
const progressBox = document.getElementById("progress-box");
const progressBar = document.getElementById("progress-bar");
const progressText = document.getElementById("progress-text");

// show the current state; returns true while the scan is still running
function showProgress(job) {
  progressBox.hidden = false;
  siteButton.disabled = job.state === "running";
  const count = job.total ? ` ${job.done}/${job.total}` : "";
  progressText.textContent = job.text + (job.state === "running" ? count : "");
  if (job.total) {
    progressBar.max = job.total;
    progressBar.value = job.done;
  } else {
    progressBar.removeAttribute("value");
  } // moving bar: total unknown
  return job.state === "running";
}

// ask the server every second until the scan ends
async function watchScan() {
  try {
    const job = await (await fetch("/site-progress")).json();
    if (showProgress(job)) {
      setTimeout(watchScan, 1000);
      return;
    }
    if (job.state === "done") {
      location.href = `/site-result/${job.report_id}?summary=${encodeURIComponent(job.text)}`;
    }
  } catch (e) {
    progressText.textContent = "Lost contact with the app. Retrying…";
    setTimeout(watchScan, 3000);
  }
}

siteButton.addEventListener("click", async () => {
  const input = document.querySelector('input[name="url"]');
  if (!input.reportValidity()) return; // address must be valid
  siteButton.disabled = true;
  const response = await fetch("/site-scan", {
    method: "POST",
    body: new URLSearchParams({ url: input.value }),
  });
  if (response.ok) {
    watchScan();
    return;
  }
  progressBox.hidden = false;
  siteButton.disabled = false;
  const data = await response.json().catch(() => ({}));
  progressText.textContent =
    data.error || "Could not start the scan. Try again later.";
});

// if a scan is already running (for example after a refresh), show it again
if (location.pathname === "/") {
  fetch("/site-progress")
    .then((r) => r.json())
    .then((job) => {
      if (job.state === "running") watchScan();
    });
}
