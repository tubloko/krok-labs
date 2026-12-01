import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import robots from "@/app/robots";
import sitemap from "@/app/sitemap";
import { FamiliesExplorer, filterFamilies } from "@/components/public/families-explorer";
import { ContactForm } from "@/components/public/contact-form";
import { PublicNav } from "@/components/public/public-nav";
import { isDemoMode } from "@/lib/demo-mode";
import { families, familyFunnel, illustrativeExamples, ledger } from "@/lib/public-data";
import { publicRouteAccess } from "@/lib/route-access";

vi.mock("server-only", () => ({}));
vi.mock("next/navigation", () => ({ usePathname: () => "/families/2" }));

const TRADING_PATHS = [
  "/dashboard",
  "/signals",
  "/positions",
  "/strategies",
  "/login",
  "/settings",
  "/api/signals",
  "/api/signals/abc/confirm",
  "/api/signals/abc/skip",
  "/api/strategies/abc/status",
  "/api/login",
  "/api/logout",
];

afterEach(() => {
  vi.unstubAllEnvs();
});

describe("public build routing", () => {
  it("sends the root to the research overview", () => {
    expect(publicRouteAccess("/")).toBe("redirect-to-overview");
  });

  it("serves only the analytics pages and the SEO files", () => {
    for (const path of [
      "/research",
      "/families",
      "/families/2",
      "/methodology",
      "/examples",
      "/examples/train-real-validation-dead",
      "/sitemap.xml",
      "/robots.txt",
      "/og.png",
    ]) {
      expect(publicRouteAccess(path), path).toBe("allow");
    }
  });

  it("answers 404 for every trading page, login and API route", () => {
    for (const path of TRADING_PATHS) {
      expect(publicRouteAccess(path), path).toBe("not-found");
    }
    expect(publicRouteAccess("/families/../signals")).toBe("not-found");
    expect(publicRouteAccess("/families/2/edit")).toBe("not-found");
  });

  it("refuses engine calls in the public build without touching the network", async () => {
    vi.stubEnv("NEXT_PUBLIC_DEMO_MODE", "1");
    expect(isDemoMode()).toBe(true);
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    const { confirmSignal, fetchSignals } = await import("@/lib/engine-api");
    await expect(fetchSignals()).rejects.toMatchObject({ status: 404 });
    await expect(confirmSignal("268119a9-3bbd-4d96-b663-8223ac43572c")).rejects.toMatchObject({
      status: 404,
    });
    expect(fetchSpy).not.toHaveBeenCalled();
    fetchSpy.mockRestore();
  });
});

describe("public navigation", () => {
  it("links the analytics pages only, never a trading surface", () => {
    render(<PublicNav />);
    const hrefs = within(screen.getByRole("navigation"))
      .getAllByRole("link")
      .map((link) => link.getAttribute("href"));
    expect(hrefs).toEqual([
      "/research",
      "/families",
      "/methodology",
      "/examples",
      "/research#contact",
    ]);
    expect(screen.getByRole("link", { name: "Families" })).toHaveAttribute("aria-current", "page");
    expect(screen.queryByText(/BUY|signals|positions|log ?in/i)).toBeNull();
  });
});

describe("public data", () => {
  it("matches the research ledger", () => {
    expect(ledger.hypothesis_rows).toBe(660);
    expect(families).toHaveLength(40);
    expect(families.reduce((sum, family) => sum + family.members_approx, 0)).toBe(682);
    expect(families.map((family) => family.number)).toEqual(
      Array.from({ length: 40 }, (_, index) => index + 1),
    );
  });

  it("derives the family funnel", () => {
    expect(familyFunnel()).toEqual({
      tested: 40,
      passedTrainSide: 11,
      passedValidation: 4,
      passedReview: 2,
      passedFinalTest: 2,
      approved: 1,
    });
  });

  it("labels every example as illustrative and keeps gates consistent", () => {
    for (const example of illustrativeExamples) {
      const firstFail = example.gates.findIndex((gate) => gate.result === "fail");
      if (firstFail >= 0) {
        expect(example.gates.slice(firstFail + 1).every((gate) => gate.result === "not-run")).toBe(
          true,
        );
      }
      const nullGate = example.gates.find((gate) => gate.gate === "Null baseline");
      expect(nullGate?.result).toBe(example.null_baseline.percentile >= 0.95 ? "pass" : "fail");
    }
  });
});

describe("families explorer", () => {
  const all = { query: "", group: "all", stage: "all", status: "all" };

  it("filters by stage and status and sorts by members", () => {
    expect(
      filterFamilies(
        families,
        { ...all, stage: "final-test" },
        { key: "number", descending: false },
      ).map((family) => family.number),
    ).toEqual([2, 34]);
    expect(
      filterFamilies(families, { ...all, status: "open" }, { key: "number", descending: false }),
    ).toHaveLength(2);
    const byMembers = filterFamilies(families, all, { key: "members", descending: true });
    expect(byMembers[0]?.number).toBe(4);
  });

  it("searches as you type", async () => {
    render(<FamiliesExplorer families={families} />);
    expect(screen.getByText("40 of 40 families")).toBeInTheDocument();
    await userEvent.type(screen.getByRole("searchbox"), "funding");
    expect(screen.queryByText("40 of 40 families")).toBeNull();
    expect(screen.getByRole("link", { name: "Funding-settlement timing" })).toHaveAttribute(
      "href",
      "/families/17",
    );
  });
});

describe("SEO files", () => {
  it("lists only analytics pages in the public sitemap", () => {
    vi.stubEnv("NEXT_PUBLIC_DEMO_MODE", "1");
    const urls = sitemap().map((entry) => new URL(entry.url).pathname);
    expect(urls).toContain("/research");
    expect(urls).toContain("/families/40");
    expect(urls.some((path) => /signals|positions|dashboard|login|api/.test(path))).toBe(false);
    expect(robots().rules).toMatchObject({ allow: "/" });
  });

  it("keeps the operator build out of search engines", () => {
    vi.stubEnv("NEXT_PUBLIC_DEMO_MODE", "0");
    expect(sitemap()).toEqual([]);
    expect(robots().rules).toMatchObject({ disallow: "/" });
  });
});

describe("illustrative equity curves", () => {
  it("move the way each period's profit factor says", () => {
    for (const example of illustrativeExamples) {
      for (const row of example.metrics) {
        const points = example.equity.filter((point) => point.period === row.period);
        if (row.profit_factor === null || points.length === 0) continue;
        const index = example.equity.indexOf(points[0]!);
        const start = index === 0 ? 1000 : example.equity[index - 1]!.equity;
        const end = points[points.length - 1]!.equity;
        expect(end > start, `${example.slug} ${row.period}`).toBe(row.profit_factor > 1);
      }
    }
  });
});

describe("contact form", () => {
  it("is a plain HTML POST to Formspree with a honeypot and a required message", () => {
    const { container } = render(<ContactForm />);
    const form = container.querySelector("form");
    expect(form).toHaveAttribute("action", "https://formspree.io/f/mdegqonp");
    expect(form).toHaveAttribute("method", "POST");
    expect(container.querySelector('input[name="name"]')).not.toBeRequired();
    expect(container.querySelector('input[name="_replyto"]')).not.toBeRequired();
    expect(container.querySelector('textarea[name="message"]')).toBeRequired();
    expect(container.querySelector('input[name="_gotcha"]')).toHaveClass("hidden");
    expect(screen.getByText(/taken to a confirmation page/)).toBeInTheDocument();
    expect(container.innerHTML).not.toMatch(/[\w.+-]+@[\w-]+\.[\w.]+/);
  });
});
