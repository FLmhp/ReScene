import pytest

from rescene.tui.process import parse_argv


@pytest.mark.parametrize(
    ("command", "argv"),
    [
        (" /run --help  ", ["run", "--help"]),
        ("report --help", ["report", "--help"]),
        ("rescene evaluate --help", ["evaluate", "--help"]),
        (r'rescene.exe preprocess --input="C:\场景 素材"', ["preprocess", r"--input=C:\场景 素材"]),
        ("/run --input '山 景' '' --run-id=\"\"", ["run", "--input", "山 景", "", "--run-id="]),
        (r'preprocess --input "C:\one two\" --scene 山', ["preprocess", "--input", "C:\\one two\\", "--scene", "山"]),
        (r'run "a\b" |  > $DATA %TEMP% *.png', ["run", r"a\b", "|", ">", "$DATA", "%TEMP%", "*.png"]),
        ("\t", []),
    ],
)
def test_split_arguments_without_shell_expansion(command: str, argv: list[str]) -> None:
    assert parse_argv(command) == argv


@pytest.mark.parametrize("command", ["run\n/quit", "run\r\n", "run\u2028report", "run\0", "run '场景", 'run "场景'])
def test_reject_input_that_cannot_be_run_as_one_command(command: str) -> None:
    with pytest.raises(ValueError):
        parse_argv(command)
