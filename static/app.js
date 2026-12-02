// show that a scan is running, and block double clicks (which would use more quota)
document.getElementById("scan-form").addEventListener("submit", () => {
  const button = document.getElementById("scan-button");
  button.disabled = true;
  button.textContent = "Scanning…";
});
