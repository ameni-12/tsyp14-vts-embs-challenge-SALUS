"""SALUS conversational assistant: the driver talks, SALUS answers (normal driving only).

    phone (talk button) --audio--> laptop assistant --Tapra speech-to-text--> text
                                                    --Gemini (system prompt)--> short reply + emotion
                                                    --Tapra text-to-speech--> audio --> phone

Safety boundary, kept by `policy.Gate`: the assistant is open only in MONITORING and DEGRADED.
The first state change away from those (SUSPECT, ALERT, ...) closes it at once, drops any turn
in flight and forgets the conversation; from then on only the recorded lines speak. Nothing
here can send evidence, cancel or delay a stop: the assistant receives DMS states and has no
path back to the DMS. Gemini never sees the event class; it may read the live sensor
readings out (never interpret them), and a driver who says they feel unwell gets the fixed
reviewed line L50, not generated advice.

The API keys (TAPRA_API_KEY, GEMINI_API_KEY) live in the laptop's environment only; the phone
authenticates with the same pairing token as the phone page.
"""
