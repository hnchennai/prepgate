// Checks the Node version, then hands over. Written for any Node: an old one must be able to
// read this file, or it would answer with a syntax error in place of a sentence.
"use strict";
var fs = require("fs");
var path = require("path");

var web = JSON.parse(fs.readFileSync(path.join(__dirname, "..", "web", "package.json"), "utf8"));
var needed = /(\d+)\.(\d+)\.(\d+)/.exec(web.engines.node).slice(1).map(Number);
var found = process.versions.node.split(".").map(Number);
var older = found[0] - needed[0] || found[1] - needed[1] || found[2] - needed[2];

if (older < 0) {
  console.error("Node.js is too old. Install Node.js " + needed[0] + "." + needed[1] + " or later from nodejs.org, then try again.");
  process.exit(1);
} else {
  import("./main.mjs").then(function (main) {
    return main.run(process.argv.slice(2));
  }).catch(function () {
    // The error is not shown: its message can hold a path.
    console.error("PrepGate could not start. The files in tools/ may be incomplete. Get them again from the repo.");
    process.exit(1);
  });
}
