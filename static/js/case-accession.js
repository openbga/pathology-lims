/* Patient paths and gynecologic fields also work through server redraws without script. */
(() => {
  const form = document.getElementById("accession-form");
  if (!form) return;
  function showPatientMode() {
    const selected = form.querySelector('input[name="patient_mode"]:checked');
    if (!selected) return;
    for (const section of form.querySelectorAll("[data-patient-mode]")) {
      section.hidden = section.dataset.patientMode !== selected.value;
    }
  }

  const caseType = form.elements.case_type;
  const gynecologicTypes = form.closest("[data-gynecology-types]").dataset.gynecologyTypes.split(" ");
  const historySections = Array.from(form.querySelectorAll("[data-gynecology-fields]"));
  const conflict = form.querySelector("[data-gynecology-conflict]");

  function showGynecology() {
    if (!historySections.length) return;
    const gynecologic = Boolean(caseType.value) && gynecologicTypes.includes(caseType.value);
    const removalSelector = "[data-other-history-row] input[type=checkbox]:checked";
    const hasRemovals = form.querySelector(removalSelector);
    const hasAnswers = historySections.some(section =>
      Array.from(section.querySelectorAll("textarea, input[type=text], select")).some(control =>
        control.value.trim() &&
        !control.closest("[data-other-history-row]")?.querySelector("input[type=checkbox]:checked")
      )
    );
    const hasErrors = historySections.some(section => section.querySelector("[aria-invalid=true]"));
    for (const section of historySections) {
      section.hidden = !gynecologic && !hasAnswers && !hasErrors && !hasRemovals;
    }
    conflict.hidden = gynecologic || !caseType.value || !hasAnswers;
  }

  form.addEventListener("change", showPatientMode);
  form.addEventListener("change", showGynecology);
  showPatientMode();
  showGynecology();

  document.addEventListener("DOMContentLoaded", () => {
    const target = form.querySelector("[data-outside-focus]");
    if (target) (target.tomselect?.focus_node ?? target).focus();
  }, { once: true });
})();
