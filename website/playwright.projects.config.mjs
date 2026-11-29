import {defineConfig,devices} from "@playwright/test";
if(!process.env.SITE_PLATFORM_URL) throw new Error("Start platform_app.py and set SITE_PLATFORM_URL to run project handoff checks.");
export default defineConfig({
  testDir:"./test",testMatch:"projects-studio.spec.mjs",workers:1,timeout:90000,
  outputDir:"test-results/projects-studio",
  use:{...devices["Desktop Chrome"],baseURL:process.env.SITE_PLATFORM_URL,viewport:{width:1440,height:1100},trace:"retain-on-failure",
    launchOptions:process.env.SITE_CHROME_EXECUTABLE?{executablePath:process.env.SITE_CHROME_EXECUTABLE}:undefined},
});
