function formatJsonText(text) {
  JSON.parse(text);
  const output = [];
  let depth = 0;
  let previous = "";
  let index = 0;
  const indent = () => "  ".repeat(depth);

  while (index < text.length) {
    const character = text[index];
    if (/\s/.test(character)) {
      index += 1;
      continue;
    }
    if (character === '"') {
      const start = index++;
      let escaped = false;
      while (index < text.length) {
        const current = text[index++];
        if (escaped) escaped = false;
        else if (current === "\\") escaped = true;
        else if (current === '"') break;
      }
      output.push(text.slice(start, index));
      previous = '"';
      continue;
    }
    if (character === "{" || character === "[") {
      depth += 1;
      if (depth > 256) throw new Error("JSON nesting exceeds 256 levels.");
      output.push(character);
      let next = index + 1;
      while (next < text.length && /\s/.test(text[next])) next += 1;
      if (text[next] !== (character === "{" ? "}" : "]")) output.push("\n", indent());
    } else if (character === "}" || character === "]") {
      depth -= 1;
      if (previous !== (character === "}" ? "{" : "[")) output.push("\n", indent());
      output.push(character);
    } else if (character === ",") {
      output.push(",\n", indent());
    } else if (character === ":") {
      output.push(": ");
    } else {
      const start = index;
      while (index < text.length && !/[\s{}\[\],:]/.test(text[index])) index += 1;
      output.push(text.slice(start, index));
      previous = "value";
      continue;
    }
    previous = character;
    index += 1;
  }
  return output.join("");
}

document.querySelectorAll(".data-table-wrap").forEach((table) => {
  const status = table.nextElementSibling;
  table.addEventListener("click", async (event) => {
    const button = event.target.closest("button.cell-copy");
    if (!button || !table.contains(button)) return;
    try {
      if (!navigator.clipboard || !navigator.clipboard.writeText) {
        throw new Error("Clipboard access is unavailable.");
      }
      await navigator.clipboard.writeText(JSON.parse(button.dataset.copyValue));
      status.textContent = "Cell value copied.";
    } catch (error) {
      status.textContent = "Could not copy the cell. Select and copy the value manually.";
    }
  });
});

document.querySelectorAll(".json-formatter").forEach((formatter) => {
  const input = formatter.querySelector("textarea");
  const status = formatter.querySelector("[data-json-status]");
  formatter.querySelector("[data-json-paste]").addEventListener("click", async () => {
    try {
      if (!navigator.clipboard || !navigator.clipboard.readText) {
        throw new Error("Clipboard access is unavailable.");
      }
      const text = await navigator.clipboard.readText();
      input.setRangeText(text, input.selectionStart, input.selectionEnd, "end");
      input.focus();
      status.textContent = "Clipboard text pasted.";
    } catch (error) {
      input.focus();
      status.textContent = "Could not read the clipboard. Paste into the box using your keyboard.";
    }
  });
  formatter.querySelector("[data-json-format]").addEventListener("click", () => {
    try {
      input.value = formatJsonText(input.value);
      status.textContent = "JSON formatted locally.";
    } catch (error) {
      status.textContent = "Could not format JSON: " + error.message;
    }
  });
});
