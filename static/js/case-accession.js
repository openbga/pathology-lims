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
    const hasAnswers = historySections.some(section =>
      Array.from(section.querySelectorAll("textarea, input[type=text], select")).some(
        control => control.value.trim()
      )
    );
    const hasErrors = historySections.some(section => section.querySelector("[aria-invalid=true]"));
    for (const section of historySections) {
      section.hidden = !gynecologic && !hasAnswers && !hasErrors;
    }
    conflict.hidden = gynecologic || !caseType.value || !hasAnswers;
  }

  form.addEventListener("change", showPatientMode);
  form.addEventListener("change", showGynecology);
  showPatientMode();
  showGynecology();
})();
