"""Documentation for the built-in parts of MAL that are not declared in any file."""

TAGS = {
    "hidden": (
        "Marks an attack step as an implementation detail, such as an intermediate step "
        "used to model defenses. Tools can leave it out of user-facing views."
    ),
    "debug": "Marks an attack step for debugging. Tools may report extra information about it.",
    "trace": "Marks an attack step to be traced by tools, for example while simulating.",
    "suppress": (
        "Keeps a defense out of the defense surface, so agents cannot enable or disable it."
    ),
}

_NO_TTC = "Time-to-compute (TTC) of an attack step, or the state of a defense."

TTC_NAMES = {
    "Enabled": "Defense that is always on. Same as `Bernoulli(1.0)`.",
    "Disabled": "Defense that is always off. Same as `Bernoulli(0.0)`.",
    "Instant": "Attack step that succeeds immediately. Same as `Bernoulli(1.0)`.",
    "Zero": "Attack step that takes no time to compute.",
    "Infinity": "Attack step that can never be computed.",
    "EasyAndCertain": "Quick to compute and always succeeds. Same as `Exponential(1.0)`.",
    "EasyAndUncertain": "Quick to compute, but only succeeds half of the time. Same as "
    "`Bernoulli(0.5)`.",
    "HardAndCertain": "Slow to compute but always succeeds. Same as `Exponential(0.1)`.",
    "HardAndUncertain": "Slow to compute and only succeeds half of the time. Same as "
    "`Exponential(0.1) * Bernoulli(0.5)`.",
    "VeryHardAndCertain": "Very slow to compute but always succeeds. Same as `Exponential(0.01)`.",
    "VeryHardAndUncertain": "Very slow to compute and only succeeds half of the time. Same as "
    "`Exponential(0.01) * Bernoulli(0.5)`.",
}

TTC_DISTRIBUTIONS = {
    "Bernoulli": (
        "Bernoulli(probability)",
        "Succeeds immediately with the given probability, otherwise never.",
    ),
    "Binomial": ("Binomial(trials, probability)", "Number of successes in `trials` attempts."),
    "Exponential": (
        "Exponential(lambda)",
        "Time until an event at rate `lambda`; the mean is `1 / lambda`.",
    ),
    "Gamma": ("Gamma(shape, scale)", "Gamma distributed time."),
    "LogNormal": ("LogNormal(mean, standardDeviation)", "Log-normally distributed time."),
    "Pareto": ("Pareto(min, shape)", "Heavy-tailed time, at least `min`."),
    "TruncatedNormal": (
        "TruncatedNormal(mean, standardDeviation)",
        "Normally distributed time, truncated at zero.",
    ),
    "Uniform": ("Uniform(min, max)", "Time uniformly distributed between `min` and `max`."),
}


def tag_hover(name: str) -> str:
    description = TAGS.get(name, "Custom tag. It has no built-in meaning; tools may interpret it.")
    return f"```mal\n@{name}\n```\n\n---\n\nAttack step modifier. {description}"


def ttc_hover(name: str) -> str | None:
    if name in TTC_NAMES:
        return f"```mal\n[{name}]\n```\n\n---\n\n{_NO_TTC}\n\n{TTC_NAMES[name]}"
    if name in TTC_DISTRIBUTIONS:
        signature, description = TTC_DISTRIBUTIONS[name]
        return f"```mal\n[{signature}]\n```\n\n---\n\n{_NO_TTC}\n\n{description}"
    return None
