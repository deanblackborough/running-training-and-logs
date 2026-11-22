// Copies the export pack to the clipboard. The clipboard needs a "secure context", which
// http://localhost and http://127.0.0.1 both count as.
(function () {
  var button = document.getElementById("copy-pack");
  if (!button) { return; }
  var status = document.getElementById("copy-status");
  var box = document.getElementById("pack-text");
  button.addEventListener("click", function () {
    box.select();
    navigator.clipboard.writeText(box.value).then(
      function () { status.textContent = "Copied. Paste it into Claude."; },
      function () { status.textContent = "Couldn't copy automatically. The text is selected: copy it yourself."; }
    );
  });
})();
