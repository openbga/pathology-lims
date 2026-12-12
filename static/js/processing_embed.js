// A saved embedding changes the scan evidence on the page behind the form.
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
      // An anchor change alone does not fetch a fresh copy of the underlying page.
      window.history.replaceState(window.history.state, "", target);
      window.location.reload();
    } else {
      window.location.assign(target);
    }
  }, true); // Read the success link before the dialog clears its content.
})();
