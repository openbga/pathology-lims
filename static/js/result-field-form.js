// The new result field form: show only the details the chosen result type takes. Without
// JavaScript every field shows, and the server refuses the ones that do not apply.
(function () {
  "use strict";
  const kind = document.getElementById("id_kind");
  if (!kind) return;
  const groups = {
    numeric: ["id_unit", "id_decimals"],
    choice: ["id_choices"],
  };
  function update() {
    Object.entries(groups).forEach(function ([value, ids]) {
      const fields = ids.map((id) => document.getElementById(id));
      // Leave entered details in reach, to clear them, after a switch to another type.
      fields[0].closest("fieldset").hidden = kind.value !== value
        && fields.every((field) => !field.value && !field.matches(".is-invalid"));
    });
  }
  kind.addEventListener("change", update);
  update();
}());
