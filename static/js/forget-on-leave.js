// Register in <head> before protected content can appear or deferred scripts can run.
(function () {
  "use strict";

  // A marked cell restores its original masked content. A standalone reveal starts with
  // the value already shown, so it falls back to its data-vr-forget-text. A whole marked
  // block is discarded, including any tables and form fields.
  var FORGET_CELL = "[data-vr-forget-cell]";
  var FORGET_CONTENT = "[data-vr-forget-content]";

  function rememberMasked(scope) {
    var root = scope && scope.querySelectorAll ? scope : document;
    var cells = Array.prototype.slice.call(root.querySelectorAll(FORGET_CELL));
    if (root.matches && root.matches(FORGET_CELL)) {
      cells.push(root);
    }
    cells.forEach(function (cell) {
      if (cell.vrMasked === undefined && !cell.querySelector("[data-vr-forget]")) {
        cell.vrMasked = cell.innerHTML;
      }
    });
  }

  function forgetCell(cell) {
    if (!cell.querySelector("[data-vr-forget]")) {
      return;
    }
    if (cell.vrMasked !== undefined) {
      cell.innerHTML = cell.vrMasked;
      if (window.htmx) {
        window.htmx.process(cell);
      }
    } else {
      cell.textContent = cell.getAttribute("data-vr-forget-text") || "";
    }
  }

  function forgetContent(block) {
    // When the page's main heading goes too, the note takes its place.
    var note = document.createElement(block.querySelector("h1") ? "h1" : "p");
    note.className = note.tagName === "H1" ? "vr-muted h6" : "vr-muted";
    note.textContent = block.getAttribute("data-vr-forget-text") || "";
    block.replaceChildren(note);
  }

  function forgetRevealed() {
    document.querySelectorAll(FORGET_CELL).forEach(forgetCell);
    document.querySelectorAll(FORGET_CONTENT).forEach(forgetContent);
  }

  document.addEventListener("DOMContentLoaded", function () { rememberMasked(document); });
  document.addEventListener("htmx:load", function (event) { rememberMasked(event.detail.elt); });
  // Showing a new value masks every other revealed cell.
  document.addEventListener("htmx:afterSwap", function (event) {
    var shown = event.detail.target;
    if (!shown || !shown.matches || !shown.matches(FORGET_CELL) || !shown.querySelector("[data-vr-forget]")) {
      return;
    }
    document.querySelectorAll(FORGET_CELL).forEach(function (cell) {
      if (cell !== shown) {
        forgetCell(cell);
      }
    });
  });

  // Clear before the browser can keep the page in history, and again on cache restore.
  window.addEventListener("pagehide", forgetRevealed);
  window.addEventListener("pageshow", function (event) {
    if (event.persisted) {
      forgetRevealed();
    }
  });
})();
