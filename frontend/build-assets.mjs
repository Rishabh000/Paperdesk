import { copyFileSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
const assets = "../src/paperdesk/api/static/assets/";
const font = "node_modules/@fontsource-variable/dm-sans/";
mkdirSync(assets, { recursive: true });
copyFileSync(font + "files/dm-sans-latin-wght-normal.woff2", assets + "dm-sans.woff2");
copyFileSync(font + "LICENSE", assets + "font-license.txt");
const notices = ["react", "react-dom", "lucide-react"].map(
  (packageName) => packageName + "\n" + readFileSync("node_modules/" + packageName + "/LICENSE", "utf8"),
);
writeFileSync(assets + "licenses.txt", notices.join("\n\n"));
