(function () {
  "use strict";
  const kind = document.getElementById("id_kind");
  const details = ["id_clone", "id_supplier", "id_protocol_note"].map(
    (id) => document.getElementById(id)
  );
  const section = details[0].closest("fieldset");
  function update() {
    // Leave entered details available to clear if staff switch to an incompatible kind.
    section.hidden = !["ihc", "ish"].includes(kind.value)
      && details.every((field) => !field.value && !field.matches(".is-invalid"));
  }
  kind.addEventListener("change", update);
  update();
}());
