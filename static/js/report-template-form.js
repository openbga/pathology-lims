// Native POSTs do all editing. Keep both newly relevant fields and incompatible entries in reach.
(function () {
  "use strict";
  const form = document.getElementById("template-editor");
  if (!form || form.dataset.templateReady) return;
  form.dataset.templateReady = "true";

  form.querySelectorAll("[data-template-question]").forEach(function (row) {
    const kind = row.querySelector("[data-template-kind] select");
    const unit = row.querySelector("[data-template-unit]");
    const input = unit.querySelector("input");
    const options = row.querySelector("[data-template-options]");
    function showFields() {
      unit.hidden = kind.value !== "number" && !input.value && !input.hasAttribute("aria-invalid");
      options.hidden = !["single", "multiple"].includes(kind.value) && !options.querySelector("fieldset");
    }
    kind.addEventListener("change", showFields);
    showFields();
  });

  // Button-only changes to an existing record also need the dialog's discard confirmation.
  form.addEventListener("submit", function (event) {
    if (/^(add|remove|review)-/.test(event.submitter?.value)) {
      form.dispatchEvent(new Event("change", { bubbles: true }));
    }
  }, true);

  const content = form.closest("#vr-form-content");
  function ready() {
    if (!form.isConnected) {
      document.removeEventListener("vr:form-ready", ready);
      return;
    }
    if (content?.getAttribute("aria-busy") === "true") return;
    document.removeEventListener("vr:form-ready", ready);
    form.querySelectorAll("[data-template-search]").forEach(function (block) {
      // The pager stays available if enhancement failed or its search needs correction.
      const select = block.parentElement.querySelector("select");
      block.hidden = Boolean(select.tomselect && !block.querySelector("[aria-invalid=true]"));
    });
    const id = form.querySelector("[data-template-focus]").dataset.templateFocus;
    const target = id ? document.getElementById(id) : form.querySelector("[role=alert]");
    if (target) {
      if (!id) target.tabIndex = -1;
      const node = target.tomselect?.focus_node || target;
      node.focus();
      node.scrollIntoView({ block: "center" });
    }
  }
  // A fragment may arrive before or after the dialog finishes enabling its controls.
  function afterControls() {
    document.addEventListener("vr:form-ready", ready);
    ready();
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", afterControls, { once: true });
  } else {
    afterControls();
  }
}());
