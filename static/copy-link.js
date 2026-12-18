document.querySelectorAll("[data-copy-link]").forEach((container) => {
  const input = container.querySelector("input");
  const button = container.querySelector("button");
  const status = container.querySelector(".copy-status");

  button.addEventListener("click", async () => {
    try {
      if (!navigator.clipboard) {
        throw new Error("Clipboard access is unavailable.");
      }
      await navigator.clipboard.writeText(input.value);
      status.textContent = "Link copied.";
    } catch (error) {
      input.focus();
      input.select();
      status.textContent = "Could not copy the link. Copy the selected text manually.";
    }
  });
});
