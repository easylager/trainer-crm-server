import { chromium } from "playwright";
import { mkdir } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = dirname(fileURLToPath(import.meta.url));
const out = join(root, "png");
await mkdir(out, { recursive: true });

const browser = await chromium.launch();
const page = await browser.newPage({
  viewport: { width: 1600, height: 2400 },
  deviceScaleFactor: 2,
});
await page.goto(`file://${join(root, "index.html")}`, { waitUntil: "networkidle" });
await page.waitForTimeout(400);
for (const el of await page.$$("[data-shot]")) {
  const id = await el.getAttribute("data-shot");
  await el.screenshot({ path: join(out, `${id}.png`) });
  console.log("ok", id);
}
await browser.close();
