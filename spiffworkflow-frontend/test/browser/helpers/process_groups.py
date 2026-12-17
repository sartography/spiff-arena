from playwright.sync_api import Page, expect


def switch_to_card_view(page: Page) -> None:
    card_view_button = page.get_by_role("button", name="Card view")
    expect(card_view_button).to_be_visible(timeout=10000)
    if card_view_button.get_attribute("aria-pressed") != "true":
        card_view_button.click()


def open_process_group(page: Page, *display_names: str) -> None:
    """Open nested process groups by clicking their cards, one level at a time.

    Click the card in the group list, not the first matching text: the side
    navigation tree shows the same names first and moves while it expands.
    """
    for display_name in display_names:
        page.get_by_test_id(f"process-group-card-{display_name}").click()
        expect(
            page.get_by_test_id(f"process-group-breadcrumb-{display_name}")
        ).to_be_visible(timeout=10000)
