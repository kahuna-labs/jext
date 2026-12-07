import { chromium } from "playwright-core";

const browser = await chromium.launch({
  executablePath: process.env.JEXT_STARTUP_BROWSER_PATH,
  headless: true,
  args: ["--no-sandbox", "--disable-dev-shm-usage", "--single-process", "--no-zygote"],
});
try {
  const page = await browser.newPage({ ignoreHTTPSErrors: true });
  const errors = [];
  page.on("pageerror", error => errors.push(String(error)));
  try {
    const response = await page.goto(process.env.JEXT_STARTUP_ORIGIN, {
      waitUntil: "domcontentloaded", timeout: 20000,
    });
    if (response.status() !== 200) throw new Error(`Document HTTP ${response.status()}`);
    await page.getByLabel("Email").first().waitFor({ timeout: 15000 });
    await page.getByLabel("Password").first().waitFor({ timeout: 5000 });
    await page.getByRole("button", { name: "Sign in", exact: true }).waitFor({ timeout: 5000 });
    if (errors.length) throw new Error(errors.join("; "));
    console.log("Built page rendered the sign-in form without a browser error");
  } catch (error) {
    console.error("Browser errors:", errors);
    console.error("Page text:", (await page.locator("body").innerText()).slice(0, 1000));
    throw error;
  }
} finally {
  await browser.close();
}
