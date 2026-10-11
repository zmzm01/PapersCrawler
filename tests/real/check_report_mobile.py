"""Exercise a locally built report in Chromium and save mobile screenshots."""

import argparse
from pathlib import Path

from playwright.sync_api import sync_playwright


def main():
    """Check responsive layout, index navigation and filtering.

    Returns
    -------
    None
        Assertion failures make the command exit unsuccessfully.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--url", default="http://127.0.0.1:8765/reports/papers-20260920/"
    )
    parser.add_argument(
        "--output", type=Path, default=Path("/tmp/paperscrawler-mobile")
    )
    parser.add_argument(
        "--browser", help="Optional installed Chromium executable"
    )
    parser.add_argument(
        "--capture-only",
        action="store_true",
        help="Capture a baseline build without asserting fixes",
    )
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=args.browser)
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        for width in (320, 375, 390, 430, 768, 1280):
            page.set_viewport_size({"width": width, "height": 844})
            page.goto(args.url)
            overflow = page.evaluate("""() => document.documentElement.scrollWidth > innerWidth
                ? [...document.querySelectorAll('main *')].map(element => ({
                    tag: element.tagName, class: element.className,
                    right: element.getBoundingClientRect().right,
                    width: element.getBoundingClientRect().width,
                    text: element.textContent.slice(0, 80)
                })).filter(item => item.right > innerWidth && item.width > 0).slice(0, 15) : []""")
            if overflow:
                print(overflow, flush=True)
                print(
                    page.evaluate("""() => ({width: innerWidth, scrollWidth: document.documentElement.scrollWidth,
                    elements: [...document.querySelectorAll('main *')]
                      .filter(element => element instanceof HTMLElement && element.getBoundingClientRect().right > innerWidth)
                      .map(element => ({tag: element.tagName, class: element.className,
                        right: element.getBoundingClientRect().right, width: element.getBoundingClientRect().width,
                        text: element.textContent.slice(0, 80)})).slice(0, 20)})"""),
                    flush=True,
                )
            if args.capture_only:
                page.screenshot(
                    path=str(args.output / f"report-{width}-baseline.png")
                )
                print(
                    f"{width}px: index height {page.locator('.report-toc').bounding_box()['height']}"
                )
                continue
            page.evaluate(
                "document.documentElement.style.scrollBehavior = 'auto'"
            )
            page.wait_for_function(
                "document.querySelector('[data-filter-status]').textContent.includes('显示')"
            )
            assert page.evaluate(
                "document.documentElement.scrollWidth <= innerWidth"
            ), width
            if width <= 760:
                index = page.locator(".mobile-paper-index")
                height = page.locator(".report-toc").bounding_box()["height"]
                assert height < 80, (width, height)
                page.screenshot(
                    path=str(args.output / f"report-{width}-collapsed.png")
                )
                index.locator("summary").click()
                assert index.get_attribute("open") is not None
                first_link = index.locator("a:visible").first
                assert first_link.bounding_box()["height"] >= 44
                page.screenshot(
                    path=str(args.output / f"report-{width}-expanded.png")
                )
                target_id = first_link.get_attribute("data-paper-target")
                first_link.click()
                page.wait_for_function(
                    "!document.querySelector('.mobile-paper-index').open"
                )
                page.wait_for_timeout(250)
                top = page.locator(f"#{target_id}").bounding_box()["y"]
                header_bottom = page.locator(".site-header").bounding_box()[
                    "height"
                ]
                assert top >= header_bottom, (width, top, header_bottom)
                page.locator("[data-mobile-index]").click()
                page.wait_for_timeout(700)
                assert index.get_attribute("open") is not None
                assert (
                    index.locator("summary").bounding_box()["y"]
                    >= header_bottom
                )
            page.locator("[data-paper-search]").fill(
                "NO-MATCH-REASSESSMENT-12345"
            )
            assert page.locator("[data-paper]:visible").count() == 0
            assert (
                page.locator("[data-mobile-paper-link]:visible").count() == 0
            )
            assert page.locator("[data-paper-link]:visible").count() == 0
            assert (
                page.locator("[data-mobile-index-count]").text_content() == "0"
            )
            page.locator("button[type=reset]").click()
            page.locator("[data-paper]:visible").first.wait_for()
            page.locator("[data-category-filter]").select_option("C")
            assert (
                page.locator(
                    '[data-paper]:visible:not([data-category="C"])'
                ).count()
                == 0
            )
            count = page.locator("[data-paper]:visible").count()
            assert page.locator(
                "[data-mobile-index-count]"
            ).text_content() == str(count)
            assert page.evaluate(
                "document.documentElement.scrollWidth <= innerWidth"
            ), width
            print(
                f"{width}px: layout, index, anchor and filters passed",
                flush=True,
            )
        assert not errors, errors
        browser.close()


if __name__ == "__main__":
    main()
