// Embedding or a loss of eligibility can leave stale scan evidence behind the form.
(function () {
  "use strict";

  const dialog = document.getElementById("vr-form-dialog");
  if (!dialog || dialog.hasAttribute("data-vr-embedding-listener")) {
    return;
  }
  dialog.setAttribute("data-vr-embedding-listener", "");
  dialog.addEventListener("hidden.bs.modal", function (event) {
    if (event.target !== dialog) {
      return;
    }
    const returnLink = dialog.querySelector("[data-vr-embedding-return]");
    if (!returnLink) {
      return;
    }
    const current = new URL(window.location.href);
    const target = new URL(returnLink.href);
    if (current.pathname === target.pathname && current.search === target.search) {
      // Make this a new GET even if only the fragment would change or the page was a POST.
      target.searchParams.append("embedding-return", "1");
    }
    window.location.replace(target.href);
  }, true); // Read the return link before the dialog clears its content.
})();
