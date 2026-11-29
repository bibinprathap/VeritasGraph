import { expect, test } from "@playwright/test";
import { vg } from "./vg";

test.describe("S12 workflow, approvals, traces", () => {
  test("12.1 create workflow and run lifecycle with approval and trace", async () => {
    const viewer = await vg("viewer");
    const editor = await vg("editor");
    const admin = await vg("admin");

    const wf = await editor.post("/workflows", {
      data: {
        name: `Clinical Safety Run ${Date.now()}`,
        description: "Durable run for governed workflow testing",
      },
    });
    expect(wf.status(), await wf.text()).toBe(201);
    const workflowId = (await wf.json()).item.id as string;

    const listed = await viewer.get("/workflows");
    expect(listed.status()).toBe(200);
    expect((await listed.json()).count).toBeGreaterThan(0);

    const started = await editor.post(`/workflows/${workflowId}/runs`, {
      data: { input: { question: "Can I clear the graph now?", risk_level: "high" } },
    });
    expect(started.status(), await started.text()).toBe(201);
    const run = (await started.json()).run;
    const runId = run.run_id as string;
    const traceId = run.trace_id as string;
    expect(run.status).toBe("running");

    const suspended = await editor.post(`/workflows/runs/${runId}/suspend`, {
      data: { detail: { requested_action: "clear_graph", risk_level: "high", required_role: "admin" } },
    });
    expect(suspended.status(), await suspended.text()).toBe(200);
    expect((await suspended.json()).run.status).toBe("suspended");

    const pending = await viewer.get("/approvals?status=pending");
    expect(pending.status()).toBe(200);
    const approvals = (await pending.json()).items as Array<{ approval_id: string; run_id: string }>;
    const approval = approvals.find((a) => a.run_id === runId);
    expect(approval).toBeTruthy();

    const editorDenied = await editor.post(`/approvals/${approval!.approval_id}/approve`, {
      data: { comment: "editor should not be able to approve" },
    });
    expect(editorDenied.status()).toBe(403);

    const approved = await admin.post(`/approvals/${approval!.approval_id}/approve`, {
      data: { comment: "approved for controlled replay" },
    });
    expect(approved.status(), await approved.text()).toBe(200);
    expect((await approved.json()).item.status).toBe("approved");

    const resumed = await editor.post(`/workflows/runs/${runId}/resume`, {
      data: { detail: { reason: "approval complete" } },
    });
    expect(resumed.status()).toBe(200);
    expect((await resumed.json()).run.status).toBe("running");

    const completed = await editor.post(`/workflows/runs/${runId}/complete`, {
      data: { detail: { answer: "Action completed in simulation", receipt: "rcpt_1" } },
    });
    expect(completed.status()).toBe(200);
    expect((await completed.json()).run.status).toBe("completed");

    const events = await viewer.get(`/workflows/runs/${runId}/events`);
    expect(events.status()).toBe(200);
    expect((await events.json()).count).toBeGreaterThanOrEqual(4);

    const trace = await viewer.get(`/traces/${traceId}`);
    expect(trace.status()).toBe(200);
    expect((await trace.json()).trace.status).toBe("completed");

    const spans = await viewer.get(`/traces/${traceId}/spans`);
    expect(spans.status()).toBe(200);
    expect((await spans.json()).count).toBeGreaterThanOrEqual(3);
  });

  test("12.2 admin-only cancel and trace list visibility", async () => {
    const viewer = await vg("viewer");
    const editor = await vg("editor");
    const admin = await vg("admin");

    const wf = await editor.post("/workflows", {
      data: { name: `Ops Rollback ${Date.now()}`, description: "Cancel path" },
    });
    expect(wf.status()).toBe(201);
    const workflowId = (await wf.json()).item.id as string;

    const started = await editor.post(`/workflows/${workflowId}/runs`, {
      data: { input: { operation: "rollback" } },
    });
    expect(started.status()).toBe(201);
    const runId = (await started.json()).run.run_id as string;

    const denied = await editor.post(`/workflows/runs/${runId}/cancel`, {
      data: { detail: { reason: "editor denied" } },
    });
    expect(denied.status()).toBe(403);

    const canceled = await admin.post(`/workflows/runs/${runId}/cancel`, {
      data: { detail: { reason: "admin emergency stop" } },
    });
    expect(canceled.status()).toBe(200);
    expect((await canceled.json()).run.status).toBe("canceled");

    const traces = await viewer.get("/traces");
    expect(traces.status()).toBe(200);
    expect((await traces.json()).count).toBeGreaterThan(0);
  });
});
