# Module 3: lecture material (notes, slide outline, quiz)

## Flow
1. Faculty upload course PDFs (`POST /offerings/{id}/materials/uploads`; PDF only, signature-checked,
   private bucket). Worker `viit:material_ingest`: pdfplumber text layer per page ->
   `viit_rules.materials.chunk_text` (~1200 chars, overlap, page kept) -> Gemini embeddings
   (`GEMINI_EMBEDDING_MODEL`, 768 dims via `output_dimensionality`) -> `app.material_chunks` (pgvector,
   HNSW cosine). A PDF without a text layer is marked `no_text` (open question #47).
2. Faculty ask for a lecture on a topic (optionally one unit). Worker `viit:material_generate`
   (LangGraph, checkpointed): embed the query -> nearest 8 chunks of THIS offering -> one LLM call
   (`lecture_material/v1`, chain `GEMINI_CHAIN_NOTES`) writes notes + slide outline + MCQs citing
   excerpt keys (S1..S8); excerpts are fenced as data -> `viit_rules.materials.check_material`
   (counts, citations point at retrieved excerpts, 4 distinct options, valid answer, no duplicates)
   -> repair with the exact reasons, max 2 rounds -> draft.
3. Faculty edit (server re-checks); submit needs a passing report; HoD approves (SoD).
4. Approval renders the `lecture_material` template (placeholder; admins can upload VIIT's) to
   DOCX/PDF. Release: Drive (DOCX + PDF), the quiz as a Google Form in the same folder
   (`LocalFormsClient` writes `<name>.form.json` locally), and a link-only email.

## Access
Owner faculty and their HoD. IQAC has no access (the proposal limits IQAC to approved course files).
Users never read chunks; only the worker does. pgTAP `016_lecture_materials`.

## Cost
Embeddings are logged in `ops.llm_calls` (`prompt_name = 'embedding'`); tokens are estimated from
characters (the API reports none). The `gemini-embedding-001` price ($0.15 per 1M input tokens, paid tier) was verified
against Google's pricing page on 2026-12-01.
