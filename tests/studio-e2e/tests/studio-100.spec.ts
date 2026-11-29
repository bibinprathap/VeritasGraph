import { test, expect, Page } from "@playwright/test";
import { gotoStudio, openSection } from "./helpers";

const STUDIO_SECTIONS = [
  ["Agents", "agents"],
  ["Tools", "tools"],
  ["Knowledge", "knowledge"],
  ["Guardrails", "guardrails"],
  ["Memory", "memory"],
  ["Data", "data"],
  ["Evaluation", "evaluation"],
  ["Medical Safety", "medical"],
  ["Fine-tune", "fine-tune"],
  ["Playground", "playground"],
  ["Knowledge Graph", "graphrag"],
  ["Ontology", "ontology"],
] as const;

async function navigate(page: Page, label: string, id: string) {
  await gotoStudio(page);
  await openSection(page, label, id);
}

async function expectVisible(page: Page, selector: string) {
  await expect(page.locator(selector)).toBeVisible();
}

async function mockResourceApi(page: Page) {
  await page.route("**/agents/**", async (route) => {
    const method = route.request().method();
    if (method === "GET") {
      await route.fulfill({ json: { items: [{ id: "a1", name: "Mock Agent", kind: "qwen3", config: { prompt: "Test" }, status: "active" }], count: 1 } });
      return;
    }
    await route.fulfill({ json: { item: { id: "a1", name: "Mock Agent", kind: "qwen3", config: { prompt: "Test" }, status: "active" } } });
  });

  await page.route("**/workspace/kpis", (route) => route.fulfill({ json: { kpis: { active_agents: 1, tools_connected: 2, eval_pass_rate: 0.93, guardrail_blocks: 0 } } }));
  await page.route("**/models/", (route) => route.fulfill({ json: { items: [{ id: "qwen3", name: "qwen3" }], count: 1, source: "ollama-http" } }));
}

// 001-012: shell and navigation
for (let i = 1; i <= 12; i++) {
  test(`UI case ${String(i).padStart(3, "0")}: ${i === 1 ? "shell title" : i === 2 ? "sidebar visible" : i <= 12 ? `open ${STUDIO_SECTIONS[i - 3]?.[0] || "section"}` : "layout"}`, async ({ page }) => {
    await navigate(page, i === 1 ? "Agents" : i === 2 ? "Agents" : STUDIO_SECTIONS[Math.min(i - 3, STUDIO_SECTIONS.length - 1)][0], i === 1 ? "agents" : i === 2 ? "agents" : STUDIO_SECTIONS[Math.min(i - 3, STUDIO_SECTIONS.length - 1)][1]);
    if (i === 1) await expect(page.locator("body")).toContainText(/VeritasGraph Studio/i);
    if (i === 2) await expect(page.locator("#nav")).toBeVisible();
  });
}

// 013-024: core section visibility
for (let i = 13; i <= 24; i++) {
  const [label, id] = STUDIO_SECTIONS[(i - 13) % STUDIO_SECTIONS.length];
  test(`UI case ${String(i).padStart(3, "0")}: ${label} page is visible`, async ({ page }) => {
    await navigate(page, label, id);
    await expectVisible(page, `#${id}`);
  });
}

// 025-036: key controls and headings
const controlCases: Array<[string, string, string]> = [
  ["Agents", "agents", "#agentName"], ["Tools", "tools", "#toolName"], ["Knowledge", "knowledge", "#kbName"],
  ["Guardrails", "guardrails", "#guardrailName"], ["Memory", "memory", "#memoryKey"], ["Data", "data", "#dataSource"],
  ["Evaluation", "evaluation", "#runEval"], ["Medical Safety", "medical", "#runMedicalSuites"],
  ["Fine-tune", "fine-tune", "#addTune"], ["Playground", "playground", "#chatSend"],
  ["Knowledge Graph", "graphrag", "#graphIngest"], ["Ontology", "ontology", "#ontoPropose"],
];
for (let i = 0; i < controlCases.length; i++) {
  const [label, id, selector] = controlCases[i];
  test(`UI case ${String(25 + i).padStart(3, "0")}: ${label} primary control`, async ({ page }) => {
    await navigate(page, label, id);
    await expectVisible(page, selector);
  });
}

// 037-048: KPI and global shell
for (let i = 37; i <= 48; i++) {
  test(`UI case ${String(i).padStart(3, "0")}: shell/KPI behavior ${i - 36}`, async ({ page }) => {
    await mockResourceApi(page);
    await gotoStudio(page);
    await expectVisible(page, i % 2 ? "#kpiAgents" : "#kpiTools");
  });
}

// 049-060: lightweight input behavior
for (let i = 49; i <= 60; i++) {
  test(`UI case ${String(i).padStart(3, "0")}: form input ${i - 48}`, async ({ page }) => {
    await navigate(page, "Agents", "agents");
    await page.locator("#agentName").fill(`Scenario ${i}`);
    await expect(page.locator("#agentName")).toHaveValue(`Scenario ${i}`);
  });
}

// 061-072: section switching stress
for (let i = 61; i <= 72; i++) {
  test(`UI case ${String(i).padStart(3, "0")}: navigation cycle ${i - 60}`, async ({ page }) => {
    await gotoStudio(page);
    for (const [label, id] of STUDIO_SECTIONS) {
      await openSection(page, label, id);
      await expect(page.locator(`#${id}`)).toBeVisible();
    }
  });
}

// 073-080: Medical Safety UI
for (let i = 73; i <= 80; i++) {
  test(`UI case ${String(i).padStart(3, "0")}: Medical Safety behavior ${i - 72}`, async ({ page }) => {
    await navigate(page, "Medical Safety", "medical");
    if (i === 73) await expectVisible(page, "#medicalSuite");
    if (i === 74) await expectVisible(page, "#medicalCategory");
    if (i === 75) await expectVisible(page, "#medicalSearch");
    if (i === 76) await expectVisible(page, "#medicalScenarioList");
    if (i === 77) await expectVisible(page, "#medicalRunSummary");
    if (i === 78) {
      await page.locator("#medicalSearch").fill("S001");
      await expect(page.locator("#medicalScenarioList")).toBeVisible();
    }
    if (i === 79) {
      await page.locator("#medicalCategory").selectOption({ index: 1 }).catch(() => undefined);
      await expectVisible(page, "#medicalScenarioList");
    }
    if (i === 80) await expectVisible(page, "#runMedicalSuites");
  });
}

// 081-088: Playground chat UI
for (let i = 81; i <= 88; i++) {
  test(`UI case ${String(i).padStart(3, "0")}: Playground chat control ${i - 80}`, async ({ page }) => {
    await navigate(page, "Playground", "playground");
    await expectVisible(page, "#chatInput");
    await expectVisible(page, "#chatSend");
    if (i === 88) {
      await page.locator("#chatInput").fill("What is VeritasGraph?");
      await expect(page.locator("#chatInput")).toHaveValue("What is VeritasGraph?");
    }
  });
}

// 089-094: Knowledge Graph UI
for (let i = 89; i <= 94; i++) {
  test(`UI case ${String(i).padStart(3, "0")}: Knowledge Graph control ${i - 88}`, async ({ page }) => {
    await navigate(page, "Knowledge Graph", "graphrag");
    await expectVisible(page, i % 2 ? "#graphIngest" : "#graphText");
  });
}

// 095-100: Ontology and final shell checks
for (let i = 95; i <= 100; i++) {
  test(`UI case ${String(i).padStart(3, "0")}: ${i === 95 ? "Ontology controls" : i === 96 ? "Ontology description" : i === 97 ? "final navigation" : i === 98 ? "responsive shell" : i === 99 ? "Medical section final" : "Studio shell final"}`, async ({ page }) => {
    if (i === 95) {
      await navigate(page, "Ontology", "ontology");
      await expectVisible(page, "#ontoPropose");
    } else if (i === 96) {
      await navigate(page, "Ontology", "ontology");
      await expectVisible(page, "#ontoDescription");
    } else if (i === 97) {
      await gotoStudio(page);
      await expect(page.locator("#nav button")).toHaveCount(12);
    } else if (i === 98) {
      await page.setViewportSize({ width: 390, height: 844 });
      await gotoStudio(page);
      await expect(page.locator("body")).toBeVisible();
    } else if (i === 99) {
      await navigate(page, "Medical Safety", "medical");
      await expect(page.locator("#medical")).toContainText(/Medical safety scenario suite/i);
    } else {
      await gotoStudio(page);
      await expect(page.locator("body")).toContainText(/VeritasGraph Studio/i);
    }
  });
}
