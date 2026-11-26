(() => {
  let nextId = 0;

  function enhance(input) {
    if (input.dataset.passwordToggleReady === "true") return;

    const inputGroup = input.closest(".input-group");
    let wrapper = null;
    if (!inputGroup) {
      wrapper = document.createElement("div");
      wrapper.className = "password-field";
      input.replaceWith(wrapper);
      wrapper.append(input);
    }

    if (!input.id) input.id = `password-field-${++nextId}`;

    const button = document.createElement("button");
    button.type = "button";
    button.className = inputGroup ? "input-group-text password-toggle" : "password-toggle";
    button.textContent = "Show";
    button.setAttribute("aria-label", "Show password");
    button.setAttribute("aria-controls", input.id);
    button.setAttribute("aria-pressed", "false");
    button.title = "Show password";

    button.addEventListener("click", () => {
      const selectionStart = input.selectionStart;
      const selectionEnd = input.selectionEnd;
      const selectionDirection = input.selectionDirection;
      const show = input.type === "password";
      input.type = show ? "text" : "password";
      button.textContent = show ? "Hide" : "Show";
      button.setAttribute("aria-label", show ? "Hide password" : "Show password");
      button.setAttribute("aria-pressed", String(show));
      button.title = show ? "Hide password" : "Show password";

      if (selectionStart !== null && selectionEnd !== null) {
        try {
          input.setSelectionRange(selectionStart, selectionEnd, selectionDirection || "none");
        } catch (_) {
          // Selection is unavailable for some browser-managed password fields.
        }
      }
    });

    if (inputGroup) {
      input.insertAdjacentElement("afterend", button);
    } else {
      wrapper.append(button);
    }
    input.dataset.passwordToggleReady = "true";
  }

  function enhancePasswords(root = document) {
    root.querySelectorAll('input[type="password"]').forEach(enhance);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => enhancePasswords(), { once: true });
  } else {
    enhancePasswords();
  }
})();
