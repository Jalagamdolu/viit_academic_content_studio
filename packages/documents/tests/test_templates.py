from viit_documents.templates import template_path


def test_template_folders_exist() -> None:
    for name in ("lesson_plan", "course_file", "question_paper"):
        assert (template_path(name) / "README.md").is_file()
