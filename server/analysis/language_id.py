"""Language routing uses acoustic evidence and keeps abstention distinct from a best guess."""
def strong_language(result, voiced_seconds):
    code, probability, ranking = result
    runner_up = max((p for other,p in ranking if other != code), default=0)
    return voiced_seconds >= .6 and probability >= .75 and probability - runner_up >= .25
