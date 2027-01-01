from app.agent.prompt import SYSTEM_PROMPT, format_history_messages


def test_presentation_and_tracking_rules_are_in_system_message_for_every_turn():
    history = [("user", "Compare my deliveries and explain the delivery fee.")]
    messages = format_history_messages(history)
    assert messages[0] == {"role": "system", "content": SYSTEM_PROMPT}
    prompt = messages[0]["content"]
    # The Markdown renderer deliberately rejects ragged rows and blank-line breaks.
    assert "matching separator row (--- per column)" in prompt
    assert "same number of cells, with no blank lines between rows" in prompt
    assert "Not available" in prompt
    assert "an ETA is an estimate, not a guaranteed arrival" in prompt
    assert "Never invent a tracking update or arrival promise" in prompt
    assert messages[1] == {"role": "user", "content": history[0][1]}
