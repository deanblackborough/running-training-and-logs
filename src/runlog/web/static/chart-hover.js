/* Hover on a run's heart rate and pace pictures, and on the dots of the diary. No libraries.

   The pictures are drawn by the server, so the page can't read numbers out of them. Pointing at one
   fetches a small file of the numbers behind it (once) and names the point under the pointer: its
   value, the time into the run and, for heart rate, its zone. The dots of the diary say their
   figures the same way. Nothing here sets an inline style attribute: the page's security policy
   forbids that, and a style property set from a script is allowed. Without this script the pages
   work as they are. */
(function () {
  "use strict";

  var tip = document.createElement("div");
  tip.className = "tip";
  tip.setAttribute("aria-hidden", "true"); // the figures are also in the pages' words and tables
  document.body.appendChild(tip);

  function say(title, lines, x, y) {
    tip.textContent = "";
    var heading = document.createElement("b");
    heading.textContent = title;
    tip.appendChild(heading);
    lines.forEach(function (line) {
      var row = document.createElement("div");
      row.textContent = line;
      tip.appendChild(row);
    });
    tip.classList.add("on");
    var left = Math.min(Math.max(8, x + 14), window.innerWidth - tip.offsetWidth - 8);
    tip.style.left = left + "px";
    tip.style.top = Math.max(8, y - tip.offsetHeight - 12) + "px";
  }

  function hush() {
    tip.classList.remove("on");
  }

  function clock(seconds) {
    seconds = Math.round(seconds);
    var hours = Math.floor(seconds / 3600);
    var minutes = Math.floor((seconds % 3600) / 60);
    var rest = String(seconds % 60).padStart(2, "0");
    return hours ? hours + ":" + String(minutes).padStart(2, "0") + ":" + rest : minutes + ":" + rest;
  }

  var ZONE_NAMES = ["Below zone 1", "Zone 1", "Zone 2", "Zone 3", "Zone 4", "Zone 5"];

  /* The point of the line nearest to a time, by halving: the points are in time order. */
  function nearest(points, minute) {
    var low = 0;
    var high = points.length - 1;
    while (high - low > 1) {
      var middle = (low + high) >> 1;
      if (points[middle][0] < minute) low = middle;
      else high = middle;
    }
    return Math.abs(points[low][0] - minute) <= Math.abs(points[high][0] - minute) ? points[low] : points[high];
  }

  function chart(wrap) {
    if (wrap.dataset.bound) return; // a chart is bound once, however often the page looks for new ones
    wrap.dataset.bound = "1";
    var data = null;
    var asked = false;
    var line = document.createElement("div");
    var dot = document.createElement("div");
    line.className = "chart-cursor";
    dot.className = "chart-dot";
    wrap.appendChild(line);
    wrap.appendChild(dot);

    function load() {
      if (asked) return;
      asked = true;
      fetch(wrap.dataset.hover)
        .then(function (response) { return response.ok ? response.json() : null; })
        .then(function (found) { data = found; })
        .catch(function () { asked = false; });
    }

    function leave() {
      line.classList.remove("on");
      dot.classList.remove("on");
      hush();
    }

    function move(event) {
      load();
      if (!data) return;
      var box = wrap.getBoundingClientRect();
      var across = (event.clientX - box.left) / box.width;
      var plot = data.plot;
      if (across < plot.left || across > plot.right) return leave();
      var minute = ((across - plot.left) / (plot.right - plot.left)) * data.minutes;
      var point = nearest(data.points, minute);
      var x = plot.left + (point[0] / data.minutes) * (plot.right - plot.left);
      var up = (point[1] - data.axis.bottom) / (data.axis.top - data.axis.bottom);
      var y = plot.bottom + up * (plot.top - plot.bottom);

      line.style.left = x * box.width + "px";
      line.style.top = (1 - plot.top) * box.height + "px";
      line.style.height = (plot.top - plot.bottom) * box.height + "px";
      dot.style.left = x * box.width + "px";
      dot.style.top = (1 - y) * box.height + "px";
      line.classList.add("on");
      dot.classList.add("on");

      var lines = [clock(point[0] * 60) + " into the run"];
      if (data.kind === "pace") {
        say(clock(point[1]) + " /km", lines, event.clientX, event.clientY);
      } else {
        if (data.zones.length) {
          var zone = data.zones.filter(function (low) { return point[1] >= low; }).length;
          lines.push(ZONE_NAMES[zone] + (zone <= 2 ? " · easy" : ""));
        }
        say(Math.round(point[1]) + " bpm", lines, event.clientX, event.clientY);
      }
    }

    wrap.addEventListener("pointerenter", load);
    wrap.addEventListener("pointermove", move);
    wrap.addEventListener("pointerleave", leave);
  }

  /* A dot of the diary: its title says what it is. The browser would show that after a pause and
     in its own style, so the text moves to the tooltip. The link keeps its aria-label. */
  function dayDot(link) {
    var text = link.getAttribute("title");
    link.removeAttribute("title");
    var split = text.indexOf(": ");
    var title = split < 0 ? text : text.slice(0, split);
    var lines = split < 0 ? [] : text.slice(split + 2).split(", ");
    link.addEventListener("pointermove", function (event) { say(title, lines, event.clientX, event.clientY); });
    link.addEventListener("pointerleave", hush);
    link.addEventListener("focus", function () {
      var box = link.getBoundingClientRect();
      say(title, lines, box.left + box.width / 2, box.top);
    });
    link.addEventListener("blur", hush);
  }

  function charts() {
    document.querySelectorAll(".chart-wrap[data-hover]").forEach(chart);
  }

  charts();
  document.querySelectorAll("table.calendar td.day a[title]").forEach(dayDot);
  /* Linking a run to a planned session moves its pace chart up the page without a reload (htmx), so
     a chart can arrive after the page loaded. */
  document.addEventListener("htmx:afterSettle", charts);
})();
