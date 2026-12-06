from app.indexing import chunk_page


def test_chunks_preserve_verbatim_offsets_and_overlap():
    text = "First invoice page.\n" + "The keyboard line has relevant evidence. " * 70
    chunks = list(chunk_page(text))
    assert len(chunks) > 1
    assert chunks[1]["start_offset"] < chunks[0]["end_offset"]
    for chunk in chunks:
        assert text[chunk["start_offset"]:chunk["end_offset"]] == chunk["source_text"]
