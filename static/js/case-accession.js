/* Both patient paths work without script. Show the selected one when script is available. */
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
  form.addEventListener("change", showPatientMode);
  showPatientMode();
})();
