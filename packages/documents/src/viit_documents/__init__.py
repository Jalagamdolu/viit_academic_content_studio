"""Document generation (rule 4: templates do the formatting; AI only fills data).

- render: docxtpl + python-docx filling of VIIT Word templates
- gotenberg: DOCX -> PDF over the internal Docker network only
- pdf: pypdf validation and pdfplumber text-layer reading
Templates live in `packages/documents/templates/<template_name>/v<N>/`.
"""
