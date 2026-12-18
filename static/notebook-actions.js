if (document.currentScript.hasAttribute("data-created")) {
  const channel = new BroadcastChannel("cliosight-notebooks");
  channel.postMessage("created");
  channel.close();
} else {
  const buttons = document.querySelectorAll("#notebook-actions button");
  for (const button of buttons) {
    button.addEventListener("click", () => {
      for (const option of buttons) {
        const panel = document.getElementById(option.getAttribute("aria-controls"));
        panel.hidden = option !== button || !panel.hidden;
        option.setAttribute("aria-expanded", String(!panel.hidden));
        if (!panel.hidden) panel.querySelector("input:not([type=hidden])").focus();
      }
    });
  }

  const form = document.getElementById("new-notebook");
  if (form.target === "_blank") {
    const channel = new BroadcastChannel("cliosight-notebooks");
    let pending = false;
    form.addEventListener("submit", () => { pending = true; });
    channel.onmessage = (event) => {
      if (pending && event.data === "created") location.reload();
    };
  }
}
