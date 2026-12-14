from patchcard.tools.cleaner import chunk_text, clean_steam_text


def test_strips_paragraphs_bold_and_images():
    raw = ('[p]What an incredible launch![/p][p][img src="{STEAM_CLAN_IMAGE}/44770983/e3.jpg"][/img][/p]'
           '[p][b]Thanks[/b] everyone.[/p]')
    assert clean_steam_text(raw) == "What an incredible launch!\n\nThanks everyone."


def test_lists_become_bullets():
    raw = ("[p]Key Changes[/p][list][*][p][b]Four Phases\n[/b]Run four times a year.[/p][/*]"
           "[*][p]More Teams[/p][/*][/list]")
    out = clean_steam_text(raw)
    assert "- Four Phases\nRun four times a year." in out
    assert "- More Teams" in out
    assert "[" not in out


def test_headings_links_and_media():
    raw = ("[h2]Gameplay[/h2][p]See [url=https://x.test]the notes[/url].[/p]"
           "[previewyoutube=abc;full][/previewyoutube][dynamiclink href=\"https://x\"][/dynamiclink]"
           "{STEAM_CLAN_LOC_IMAGE}/3703047/ab.png Her whole life")
    out = clean_steam_text(raw)
    assert out.startswith("## Gameplay")
    assert "See the notes." in out
    assert "previewyoutube" not in out and "dynamiclink" not in out and "STEAM_CLAN" not in out
    assert out.endswith("Her whole life")


def test_keeps_bracketed_words_in_body():
    raw = "[p][Hero] Bex damage reduced from 60 to 55[/p][p][MAP] Dust II fix[/p]"
    out = clean_steam_text(raw)
    assert "[Hero] Bex damage reduced from 60 to 55" in out
    assert "[MAP] Dust II fix" in out


def test_html_contents_and_entities():
    raw = "<p>Patch &amp; fixes</p><ul><li>Fix A</li><li>Fix B</li></ul>"
    out = clean_steam_text(raw)
    assert "Patch & fixes" in out
    assert "- Fix A" in out and "- Fix B" in out
    assert "<" not in out


def test_chunk_text_respects_limit_and_keeps_content():
    paras = [f"para {i} " + "x" * 80 for i in range(50)]
    text = "\n\n".join(paras)
    chunks = chunk_text(text, max_chars=500)
    assert all(len(c) <= 500 for c in chunks)
    assert "".join(c.replace("\n", "") for c in chunks) == text.replace("\n", "")


def test_chunk_text_splits_giant_line():
    chunks = chunk_text("y" * 1200, max_chars=500)
    assert [len(c) for c in chunks] == [500, 500, 200]


def test_chunk_text_short_and_empty():
    assert chunk_text("short") == ["short"]
    assert chunk_text("") == []
