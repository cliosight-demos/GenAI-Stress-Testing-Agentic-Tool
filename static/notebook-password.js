function setVisible(field, visible) {
  const button = field.querySelector(".reveal");
  field.querySelector("input").type = visible ? "text" : "password";
  button.title = visible ? "Hide password" : "Show password";
  button.setAttribute("aria-label", button.title);
}

for (const field of document.querySelectorAll(".jupyter-admin .notebook-field")) {
  const input = field.querySelector("input");
  field.querySelector(".reveal").addEventListener("click", () => {
    setVisible(field, input.type === "password");
    input.focus();
  });
}
