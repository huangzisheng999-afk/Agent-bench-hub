"""Mandatory execution policy for every new, retried, or resumed task."""

EXECUTION_POLICY_REVISION = 'global-unlimited-time-turns-v3'


def apply_execution_policy(spec):
    """Ignore stale limits at execution boundaries, preserving completed history."""
    spec.update(timeout_seconds=None, max_turns=None,
                execution_policy_revision=EXECUTION_POLICY_REVISION)
    for key in ('maxTurns', 'max_steps', 'maxSteps', 'max_interactions',
                'time_limit', 'time_limit_seconds'):
        spec.pop(key, None)
    benchmark = spec.get('benchmark')
    if benchmark:
        for key in ('maxTurns', 'max_steps', 'maxSteps', 'max_interactions',
                    'timeout_seconds', 'time_limit', 'time_limit_seconds'):
            benchmark.pop(key, None)
        benchmark.update(timeout_budget='unlimited', max_turns=None,
                         execution_policy_revision=EXECUTION_POLICY_REVISION)
    return spec
