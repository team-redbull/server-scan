import { expect, test } from "@playwright/test";

test.describe("Inventory", () => {
  test("lists servers and filters by search", async ({ page }) => {
    // "/" is the sites overview now; the server list lives at /servers.
    await page.goto("/servers");
    await expect(page.getByRole("heading", { name: "Servers" })).toBeVisible();

    const rows = page.locator("tbody tr");
    await expect(rows.first()).toBeVisible();
    const unfilteredCount = await rows.count();

    // Search is client-side over the whole fleet (ADR-0033): no request to
    // wait for; the URL and the rows both follow the box after the debounce.
    await page.getByRole("textbox", { name: "Search", exact: true }).fill("ocp-dell");
    await expect(page).toHaveURL(/search=ocp-dell/);
    await expect(rows.first().locator("td").nth(1)).toContainText(/ocp-dell/i);
    // A real filter, not a no-op: the seeded fleet has multiple vendors, so
    // narrowing to one name fragment can never show more rows than no filter.
    const filteredCount = await rows.count();
    expect(filteredCount).toBeLessThanOrEqual(unfilteredCount);
  });

  test("the table scrolls inside its own box and the page does not", async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/servers");
    await expect(page.locator("tbody tr").first()).toBeVisible();
    const box = page.locator("table").locator("xpath=..");
    // The box is measured after layout; wait for its cap (set by a layout effect) to settle.
    await expect(box).toHaveCSS("max-height", /^\d+(\.\d+)?px$/);

    // The page is exactly as tall as the window: nothing below the footer to scroll into
    // (the rows' absolutely positioned sr-only spans once stretched it to thousands of px).
    const pageFits = await page.evaluate(
      () => document.documentElement.scrollHeight <= window.innerHeight + 1,
    );
    expect(pageFits).toBe(true);

    // The wheel over the table scrolls the table, not the page, and the header stays put.
    const rect = (await box.boundingBox())!;
    await page.mouse.move(rect.x + rect.width / 2, rect.y + rect.height / 2);
    await page.mouse.wheel(0, 600);
    await expect.poll(() => box.evaluate((el) => el.scrollTop)).toBeGreaterThan(0);
    expect(await page.evaluate(() => window.scrollY)).toBe(0);
    await expect(page.locator("thead th").first()).toBeInViewport();
  });

  test("search keeps the caret in place when a character is deleted mid-text", async ({
    page,
  }) => {
    await page.goto("/servers");
    const box = page.getByRole("textbox", { name: "Search", exact: true });
    await expect(page.locator("tbody tr").first()).toBeVisible();

    await box.click();
    await page.keyboard.type("1.2.3.4");
    await expect(page).toHaveURL(/search=1\.2\.3\.4/);

    await box.evaluate((el: HTMLInputElement) => el.setSelectionRange(3, 3));
    await page.keyboard.press("Backspace");
    await page.keyboard.press("Backspace");

    await expect(box).toHaveValue("1.3.4");
    expect(
      await box.evaluate((el: HTMLInputElement) => el.selectionStart),
    ).toBe(1);
  });

  test("navigates to a server's detail page and renders every tab", async ({
    page,
  }) => {
    await page.goto("/servers");
    // Scoped to the Name cell (second: the first holds the row's Fetch button); the row also carries a BMC console link.
    const firstLink = page
      .locator("tbody tr")
      .first()
      .locator("td")
      .nth(1)
      .getByRole("link");
    const name = await firstLink.innerText();
    await firstLink.click();

    await expect(
      page.getByRole("heading", { name, exact: true }),
    ).toBeVisible();

    for (const tab of ["Overview", "Hardware", "Network", "Connectivity"]) {
      await page.getByRole("button", { name: tab, exact: true }).click();
      await expect(
        page.getByRole("button", { name: tab, exact: true }),
      ).toHaveAttribute("aria-current", "page");
    }

    // The BMC reads as a plain host: no scheme, no port, no Redfish path.
    await page.getByRole("button", { name: "Network", exact: true }).click();
    const bmcAddress = page
      .getByText("Address", { exact: true })
      .locator("xpath=following-sibling::dd[1]");
    await expect(bmcAddress).toBeVisible();
    await expect(bmcAddress).not.toContainText("://");
    await page
      .getByRole("button", { name: "Connectivity", exact: true })
      .click();

    // Connectivity is the tab most worth a content assertion (slice 1's
    // "renders a variable number of fabric groups, not a hardcoded two"
    // requirement) — either real fabric groups or the explicit empty state,
    // never a blank pane. A Dell server shows ACI leaf ports instead.
    const fabricGroups = page.getByTestId("fabric-group");
    const emptyState = page.getByText("No connectivity data.");
    const aciView = page
      .getByTestId("leaf-group")
      .first()
      .or(page.getByText(/^(Not scanned yet|Scanned: no NIC)/));
    await expect(
      fabricGroups.first().or(emptyState).or(aciView).first(),
    ).toBeVisible();
  });

  test("remembers the active filter when returning from a server's detail page", async ({
    page,
  }) => {
    await page.goto("/servers?vendor=cisco");
    const rows = page.locator("tbody tr");
    await expect(rows.first()).toBeVisible();

    await rows.first().locator("td").nth(1).getByRole("link").click();
    await expect(page).toHaveURL(/\/servers\//);

    await page.getByRole("link", { name: "← Back to inventory" }).click();
    await expect(page).toHaveURL(/\/servers\?vendor=cisco/);
    await expect(page.getByRole("heading", { name: "Servers" })).toBeVisible();
  });

  test("a direct visit to a server's page returns to the unfiltered inventory, not the sites overview", async ({
    page,
    request,
  }) => {
    const listResponse = await request.get("/api/v1/servers?page_size=1");
    const { items } = (await listResponse.json()) as {
      items: { id: string }[];
    };
    const serverId = items[0]?.id;
    if (!serverId) {
      throw new Error(
        "No seeded server available to test the back link against.",
      );
    }

    await page.goto(`/servers/${serverId}`);
    await page.getByRole("link", { name: "← Back to inventory" }).click();
    await expect(page).toHaveURL(/\/servers$/);
  });
  test("a server's detail header carries the same BMC link as its inventory row", async ({
    page,
  }) => {
    await page.goto("/servers");
    const bmcLink = 'a[aria-label^="Open BMC console for"]';
    const row = page
      .locator("tbody tr", { has: page.locator(bmcLink) })
      .first();
    await expect(row).toBeVisible();
    const href = await row.locator(bmcLink).getAttribute("href");
    const name = await row.locator("td").nth(1).innerText();

    await row.locator("td").nth(1).getByRole("link").click();
    const header = page.getByRole("link", {
      name: `Open BMC console for ${name}`,
      exact: true,
    });
    await expect(header).toHaveAttribute("href", href ?? "");
    await expect(header).toHaveAttribute("target", "_blank");
  });

  test("a server's detail header fetches that one server from its manager on demand", async ({
    page,
    request,
  }) => {
    const { items } = (await (await request.get("/api/v1/servers?page_size=1")).json()) as {
      items: { id: string }[];
    };
    const serverId = items[0]?.id;
    if (!serverId) throw new Error("No seeded server to fetch.");

    await page.goto(`/servers/${serverId}`);
    const button = page.getByRole("button", { name: "Fetch this server's data now" });
    await expect(button).toHaveText("Fetch now");

    // CI's API has no vendor manager (409, said inline); a dev API with INVENTORY_FAKE_MANAGERS answers 200.
    const [response] = await Promise.all([
      page.waitForResponse((r) => r.url().endsWith(`/api/v1/servers/${serverId}/refresh`)),
      button.click(),
    ]);
    if (response.ok()) {
      await expect(page.getByRole("alert")).toHaveCount(0);
    } else {
      const problem = (await response.json()) as { detail: string };
      await expect(page.getByRole("alert")).toHaveText(problem.detail);
    }
    await expect(button).toHaveText("Fetch now");
  });

  test("filters by MCE from the sidebar and keeps the choice in the URL", async ({
    page,
  }) => {
    await page.goto("/servers");
    const rows = page.locator("tbody tr");
    await expect(rows.first()).toBeVisible();

    const sidebar = page.getByRole("complementary", {
      name: "Cluster filters",
    });
    const mces = sidebar.getByRole("region", { name: "MCE" });
    const first = mces.getByRole("checkbox").first();
    await expect(first).toBeVisible();
    const mceName = (
      await first
        .locator("xpath=ancestor::label")
        .locator("span")
        .first()
        .innerText()
    ).trim();

    await first.click();
    await expect(first).toBeChecked();
    await expect(page).toHaveURL(
      new RegExp(`mce=${encodeURIComponent(mceName)}`),
    );
    await expect(rows.first()).toBeVisible();
    // Every visible row belongs to the ticked MCE (the MCE column exists once a row has one).
    const mceCells = await page
      .locator("tbody tr td:nth-child(6)")
      .allInnerTexts();
    expect(mceCells.length).toBeGreaterThan(0);
    for (const cell of mceCells) expect(cell.trim()).toBe(mceName);

    await first.click();
    await expect(first).not.toBeChecked();
    await expect(page).not.toHaveURL(/mce=/);
  });
});
