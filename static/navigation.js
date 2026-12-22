// Treat the header menus and gallery options as dismissible disclosures.
const panels = document.querySelectorAll('.menu, #displayOptions');
function dismissOutside(event) {
  for (const panel of panels) {
    if (panel.open && !panel.contains(event.target)) panel.open = false;
  }
}
document.addEventListener('click', dismissOutside);
document.addEventListener('focusin', dismissOutside);
document.addEventListener('keydown', event => {
  if (event.key !== 'Escape') return;
  for (const panel of panels) {
    if (!panel.open) continue;
    panel.open = false;
    panel.querySelector('summary').focus();
  }
});
