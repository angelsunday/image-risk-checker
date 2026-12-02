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
