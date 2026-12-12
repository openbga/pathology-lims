/* Replace a single explicitly requested code using the literal choices in this form. */
(function () {
  "use strict";

  const initialized = new WeakSet();
  const leftBoundary = /[\s([{'"“‘]/u;
  const rightBoundary = /[\s)\]}.,!?;:'"”’…]/u;
  const wholeCode = /^\/([A-Za-z][A-Za-z0-9-]{0,23})$/;

  function tokenAtSelection(field) {
    const value = field.value;
    let start = field.selectionStart;
    let end = field.selectionEnd;
    if (start === end) {
      // Allow the caret inside the token as well as just after it.
      const left = /\/[A-Za-z0-9-]*$/.exec(value.slice(0, start));
      if (!left) return null;
      start = left.index;
      end += /^[A-Za-z0-9-]*/.exec(value.slice(end))[0].length;
    }
    if ((start > 0 && !leftBoundary.test(value[start - 1])) ||
        (end < value.length && !rightBoundary.test(value[end]))) {
      return null;
    }
    const match = wholeCode.exec(value.slice(start, end));
    return match ? { code: match[1].toUpperCase(), start, end } : null;
  }

  function initialize() {
    for (const wrapper of document.querySelectorAll("[data-text-snippets]")) {
      const button = wrapper.querySelector("[data-snippet-insert]");
      if (!button || initialized.has(wrapper)) continue;
      initialized.add(wrapper);

      const field = wrapper.querySelector("textarea");
      const status = wrapper.querySelector("[data-snippet-status]");
      const instructions = wrapper.querySelector("[data-snippet-instructions]");
      let composing = false;

      function insert() {
        if (composing || field.disabled || field.readOnly) return;
        const token = tokenAtSelection(field);
        field.focus();
        if (!token) {
          status.textContent = "Place the cursor in or after a /CODE, or select the complete code.";
          return;
        }

        const choice = Array.from(wrapper.querySelectorAll("[data-snippet-code]"))
          .find((entry) => entry.dataset.snippetCode === token.code);
        if (!choice) {
          status.textContent = "This code is unavailable for this field.";
          return;
        }
        const text = choice.textContent;
        const length = field.value.length - (token.end - token.start) + text.length;
        if (field.maxLength >= 0 && length > field.maxLength) {
          status.textContent = "This snippet would exceed the field's character limit.";
          return;
        }

        field.setRangeText(text, token.start, token.end, "end");
        field.dispatchEvent(new Event("input", { bubbles: true }));
        status.textContent = "Snippet inserted.";
      }

      field.addEventListener("compositionstart", () => { composing = true; });
      field.addEventListener("compositionend", () => { composing = false; });
      field.addEventListener("input", () => { status.textContent = ""; });
      field.addEventListener("keydown", (event) => {
        if (event.key === "Enter" && event.altKey && !event.ctrlKey && !event.metaKey &&
            !event.shiftKey && !event.isComposing && !composing && event.keyCode !== 229) {
          event.preventDefault();
          if (!event.repeat) insert();
        }
      });
      button.addEventListener("pointerdown", (event) => {
        // Tapping the button keeps the textarea's caret, including during mobile input.
        if (document.activeElement === field) event.preventDefault();
      });
      button.addEventListener("click", insert);
      field.setAttribute("aria-keyshortcuts", "Alt+Enter");
      const describedBy = field.getAttribute("aria-describedby");
      field.setAttribute("aria-describedby", [describedBy, instructions.id].filter(Boolean).join(" "));
      instructions.hidden = false;
      button.hidden = false;
    }
  }

  if (document.documentElement.hasAttribute("data-vr-snippet-script")) return;
  document.documentElement.setAttribute("data-vr-snippet-script", "");
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initialize);
  } else {
    initialize();
  }
  document.addEventListener("htmx:afterSettle", initialize);
  document.addEventListener("vr:form-ready", initialize);
}());
