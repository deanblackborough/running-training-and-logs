// Copies the export pack to the clipboard. The clipboard needs a "secure context": https, or
// http://localhost and http://127.0.0.1. On plain http at any other address (a NAS by its name, say)
// there is no navigator.clipboard at all, so the older copy command is tried, and failing that the
// text is left selected for copying by hand.
(function () {
  var button = document.getElementById("copy-pack");
  if (!button) { return; }
  var status = document.getElementById("copy-status");
  var box = document.getElementById("pack-text");
  var copied = "Copied. Paste it into Claude.";
  var byHand = "Couldn't copy automatically. The text is selected: copy it yourself.";
  button.addEventListener("click", function () {
    box.select();
    if (!navigator.clipboard) {
      var done = false;
      try { done = document.execCommand("copy"); } catch (error) { done = false; }
      status.textContent = done ? copied : byHand;
      return;
    }
    navigator.clipboard.writeText(box.value).then(
      function () { status.textContent = copied; },
      function () { status.textContent = byHand; }
    );
  });
})();
