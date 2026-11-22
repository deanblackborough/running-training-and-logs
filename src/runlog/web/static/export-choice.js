// On the Export page, typing in one of the choices selects it, so you don't also have to click its
// round button. Without this script the page still works: you click the button yourself.
(function () {
  document.querySelectorAll(".pick").forEach(function (row) {
    var radio = row.querySelector('input[type="radio"]');
    if (!radio) { return; }
    row.addEventListener("input", function (event) {
      if (event.target !== radio) { radio.checked = true; }
    });
  });
})();
