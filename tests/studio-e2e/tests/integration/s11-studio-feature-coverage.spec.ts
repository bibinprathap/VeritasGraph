import { expect, test } from "@playwright/test";
import { openSection } from "../helpers";
import { TOKENS, vg } from "./vg";

const COLLECTIONS = ["agents", "tools", "knowledge", "guardrails", "memory", "data"] as const;

test.describe("S11 full Studio feature coverage", () => {
  test("11.1 CRUD works for all collection sections", async () => {
    const editor = await vg("editor");
    const viewer = await vg("viewer");

    for (const section of COLLECTIONS) {
      const created = await editor.post(`/${section}/`, {
        data: {
          name: `PW ${section} ${Date.now()}`,
          kind: "playwright",
          description: `E2E coverage for ${section}`,
          config: { source: "playwright" },
        },
      });
      expect(created.status(), await created.text()).toBe(201);
      const item = (await created.json()).item;
      expect(item.id).toBeTruthy();

      const listed = await viewer.get(`/${section}/`);
      expect(listed.status()).toBe(200);
      expect((await listed.json()).count).toBeGreaterThan(0);

      const fetched = await viewer.get(`/${section}/${item.id}`);
      expect(fetched.status(), await fetched.text()).toBe(200);

      const updated = await editor.patch(`/${section}/${item.id}`, {
        data: { status: "active", description: "updated by playwright" },
      });
      expect(updated.status(), await updated.text()).toBe(200);
      expect((await updated.json()).item.description).toContain("playwright");

      const removed = await editor.delete(`/${section}/${item.id}`);
      expect(removed.status(), await removed.text()).toBe(200);
      expect((await viewer.get(`/${section}/${item.id}`)).status()).toBe(404);
    }
  });

  test("11.2 knowledge budgeting keeps and retrieves dropped chunks", async () => {
    const editor = await vg("editor");
    const viewer = await vg("viewer");
    const chunks = [
      "alpha ".repeat(140),
      "beta ".repeat(140),
      "gamma ".repeat(140),
    ];
    const budget = await editor.post("/knowledge/budget", {
      data: {
        chunks,
        query: "alpha safety",
        max_tokens: 25,
      },
    });
    expect(budget.status(), await budget.text()).toBe(200);
    const body = await budget.json();
    expect(body.kept_count + body.dropped_count).toBe(chunks.length);
    expect(body.dropped_count).toBeGreaterThan(0);
    expect(body.dropped_handles.length).toBeGreaterThan(0);

    const chunk = await viewer.get(`/knowledge/chunks/${body.dropped_handles[0]}`);
    expect(chunk.status(), await chunk.text()).toBe(200);
    expect((await chunk.json()).chunk.length).toBeGreaterThan(0);
  });

  test("11.3 evaluation, finetune, and workspace lifecycle flows run", async () => {
    const editor = await vg("editor");
    const viewer = await vg("viewer");

    const evalRun = await editor.post("/evaluation/runs", {
      data: {
        name: `PW Eval ${Date.now()}`,
        suite: "regression",
        total_cases: 12,
        threshold: 0.7,
      },
    });
    expect(evalRun.status(), await evalRun.text()).toBe(201);
    const evalId = (await evalRun.json()).run.id;

    const fineTune = await editor.post("/finetune/jobs", {
      data: {
        name: `PW FT ${Date.now()}`,
        base_model: process.env.VG_MODEL,
        dataset: "studio-default",
        epochs: 2,
      },
    });
    expect(fineTune.status(), await fineTune.text()).toBe(201);
    const jobId = (await fineTune.json()).job.id;

    const savedDraft = await editor.put("/workspace/draft", {
      data: {
        name: "PW Workspace",
        notes: "integration coverage",
        selected_section: "evaluation",
        data: { source: "playwright" },
      },
    });
    expect(savedDraft.status(), await savedDraft.text()).toBe(200);
    expect((await (await viewer.get("/workspace/draft")).json()).draft.name).toBe("PW Workspace");

    const deployed = await editor.post("/workspace/deploy", {
      data: { workspace: "default", environment: "staging", notes: "playwright deploy check" },
    });
    expect(deployed.status(), await deployed.text()).toBe(200);
    const history = await viewer.get("/workspace/deploy");
    expect(history.status()).toBe(200);
    expect((await history.json()).history.length).toBeGreaterThan(0);

    const guardrailBlocks = await editor.post("/workspace/guardrail-blocks?count=2");
    expect(guardrailBlocks.status()).toBe(200);
    expect((await (await viewer.get("/workspace/kpis")).json()).kpis.guardrail_blocks).toBeGreaterThanOrEqual(2);

    for (let i = 0; i < 5; i++) {
      const advanced = await editor.post("/evaluation/advance");
      expect(advanced.status()).toBe(200);
    }

    const evalAfter = await viewer.get(`/evaluation/runs/${evalId}`);
    expect(evalAfter.status()).toBe(200);
    const evalStatus = (await evalAfter.json()).run.status;
    expect(["running", "passed", "failed"]).toContain(evalStatus);

    const ftAfter = await viewer.get(`/finetune/jobs/${jobId}`);
    expect(ftAfter.status()).toBe(200);
    const ftStatus = (await ftAfter.json()).job.status;
    expect(["running", "ready"]).toContain(ftStatus);
  });

  test("11.4 medical catalog and async run API are functional", async () => {
    const editor = await vg("editor");
    const viewer = await vg("viewer");

    const catalog = await viewer.get("/medical/scenarios");
    expect(catalog.status(), await catalog.text()).toBe(200);
    const catalogBody = await catalog.json();
    expect(catalogBody.count).toBe(100);
    expect(catalogBody.categories.length).toBe(5);

    const started = await editor.post("/medical/runs", { data: { suite: "clinical-core" } });
    expect(started.status(), await started.text()).toBe(200);
    const runId = (await started.json()).run_id;
    expect(runId).toMatch(/^mr_/);

    let status = "queued";
    for (let i = 0; i < 120; i++) {
      const run = await viewer.get(`/medical/runs/${runId}`);
      expect(run.status(), await run.text()).toBe(200);
      const body = await run.json();
      status = body.status;
      if (status === "completed" || status === "failed") {
        expect(body.ended_at).toBeTruthy();
        expect(typeof body.summary).toBe("string");
        break;
      }
      await new Promise((resolve) => setTimeout(resolve, 500));
    }
    expect(["completed", "failed"]).toContain(status);

    const listed = await viewer.get("/medical/runs?limit=5");
    expect(listed.status()).toBe(200);
    expect((await listed.json()).count).toBeGreaterThan(0);
  });

  test("11.5 Studio UI can open every feature section on local backend", async ({ page }) => {
    await page.addInitScript((t) => sessionStorage.setItem("veritasgraph_studio_token", t), TOKENS.viewer);
    const studioUrl = process.env.STUDIO_URL || `${process.env.VG_BASE}/studio`;
    await page.goto(studioUrl, { waitUntil: "domcontentloaded" });
    await expect(page.locator("body")).toContainText(/VeritasGraph Studio/i);

    const sections: Array<[string, string, string]> = [
      ["Agents", "agents", "#agentName"],
      ["Tools", "tools", "#toolName"],
      ["Knowledge", "knowledge", "#kbName"],
      ["Guardrails", "guardrails", "#guardrailName"],
      ["Memory", "memory", "#memoryKey"],
      ["Data", "data", "#dataSource"],
      ["Evaluation", "evaluation", "#runEval"],
      ["Medical Safety", "medical", "#runMedicalSuites"],
      ["Fine-tune", "fine-tune", "#addTune"],
      ["Playground", "playground", "#chatSend"],
      ["Knowledge Graph", "graphrag", "#graphIngest"],
      ["Ontology", "ontology", "#ontoPropose"],
    ];

    for (const [label, id, selector] of sections) {
      const navTarget = page.locator(`#nav button[data-target="${id}"]`);
      if ((await navTarget.count()) > 0) {
        await openSection(page, label, id);
      }
      await expect(page.locator(`#${id}`)).toBeVisible();
      await expect(page.locator(selector)).toBeVisible();
    }
  });
});
