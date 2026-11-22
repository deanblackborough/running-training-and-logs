// On the main page the weeks and months tables sit side by side on a laptop, both open. On a narrow
// screen they would push the run list far down the page, so the months table starts closed there.
// Without this script both tables stay open and the page still works.
(function () {
  var narrow = window.matchMedia("(max-width: 60rem)");
  if (!narrow.matches) { return; }
  document.querySelectorAll("details[data-closed-on-narrow]").forEach(function (table) {
    table.removeAttribute("open");
  });
})();
