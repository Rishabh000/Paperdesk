import { copyFileSync, mkdirSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
const assets = "../src/paperdesk/api/static/assets/";
const font = "node_modules/@fontsource-variable/dm-sans/";
mkdirSync(assets, { recursive: true });
copyFileSync(font + "files/dm-sans-latin-wght-normal.woff2", assets + "dm-sans.woff2");
copyFileSync(font + "LICENSE", assets + "font-license.txt");
const notices = [];
const { packages } = JSON.parse(readFileSync("package-lock.json", "utf8"));
for (const [dir, info] of Object.entries(packages)) {
  if (!dir || info.dev || dir.startsWith("node_modules/@types/") || dir + "/" === font) continue;
  const license = readdirSync(dir).find((name) => /^licen[cs]e(\.|$)/i.test(name));
  if (!license) throw Error("Missing license for " + dir);
  notices.push(dir.slice("node_modules/".length) + "\n" + readFileSync(dir + "/" + license, "utf8"));
}
writeFileSync(assets + "licenses.txt", notices.join("\n\n"));
