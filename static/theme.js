(() => {
  const key = "cliosight-theme";
  let theme = "light";
  let storageError = "";

  function applyTheme(value) {
    theme = value;
    document.documentElement.dataset.theme = value;
    const toggle = document.getElementById("theme-toggle");
    if (toggle) {
      const isDark = value === "dark";
      toggle.setAttribute("aria-pressed", String(isDark));
      toggle.textContent = isDark ? "Switch to light mode" : "Switch to dark mode";
      toggle.setAttribute("aria-label", toggle.textContent);
    }
  }

  try {
    const saved = localStorage.getItem(key);
    if (saved === "dark" || saved === "light") {
      theme = saved;
    } else if (saved !== null) {
      storageError = "Saved theme is invalid; light mode is active.";
      console.warn(storageError);
    }
  } catch (error) {
    storageError = "Theme preference could not be read.";
    console.warn(storageError, error);
  }
  applyTheme(theme);

  document.addEventListener("DOMContentLoaded", () => {
    const toggle = document.getElementById("theme-toggle");
    const status = document.getElementById("theme-status");
    toggle.hidden = false;
    applyTheme(theme);
    status.textContent = storageError;
    toggle.addEventListener("click", () => {
      applyTheme(theme === "dark" ? "light" : "dark");
      try {
        localStorage.setItem(key, theme);
        status.textContent = "";
      } catch (error) {
        status.textContent = "Theme preference could not be saved.";
        console.warn(status.textContent, error);
      }
    });
  });

  window.addEventListener("storage", (event) => {
    if (event.key === key && (event.newValue === "light" || event.newValue === "dark")) {
      applyTheme(event.newValue);
    }
  });
})();
