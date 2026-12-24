// Fills in the latest release's version and download links, and the Copy button.
(function () {
  var repo = "dqfc/Orchard";
  var ua = navigator.userAgent;
  var os = /Windows/.test(ua) ? "dl-windows" : /Mac OS X|Macintosh/.test(ua) ? "dl-mac-arm" : /Linux|X11/.test(ua) ? "dl-linux" : null;
  if (os) document.getElementById(os).classList.add("recommended");

  fetch("https://api.github.com/repos/" + repo + "/releases/latest")
    .then(function (r) { return r.ok ? r.json() : null; })
    .then(function (rel) {
      if (!rel) return;
      document.getElementById("version").textContent =
        "Version " + rel.tag_name.replace(/^v/, "") + " \u00b7 " +
        new Date(rel.published_at).toLocaleDateString(undefined, { year: "numeric", month: "long", day: "numeric" });
      var find = function (re) {
        var a = (rel.assets || []).filter(function (x) { return re.test(x.name); })[0];
        return a && a.browser_download_url;
      };
      var map = { "dl-windows": /windows.*\.zip$/, "dl-mac-arm": /macos-arm64\.dmg$/, "dl-mac-intel": /macos-intel\.dmg$/, "dl-deb": /\.deb$/ };
      Object.keys(map).forEach(function (id) {
        var url = find(map[id]);
        if (url) document.getElementById(id).href = url;
      });
    })
    .catch(function () {});

  document.querySelectorAll(".copy").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var text = btn.parentNode.querySelector("code").textContent;
      navigator.clipboard.writeText(text).then(function () {
        btn.textContent = "Copied";
        setTimeout(function () { btn.textContent = "Copy"; }, 1600);
      });
    });
  });

  // Keep the nav's highlighted item in step with the section on screen.
  var links = document.querySelectorAll('#globalnav a[href^="#"], #productheader a[href^="#"]:not(.button-buy)');
  var ids = ["overview", "features", "video", "specs", "download"];
  window.addEventListener("scroll", function () {
    var cur = "overview";
    ids.forEach(function (id) {
      var el = document.getElementById(id);
      if (el && el.getBoundingClientRect().top < 160) cur = id;
    });
    links.forEach(function (a) { a.classList.toggle("current", a.getAttribute("href") === "#" + cur); });
  }, { passive: true });
})();
