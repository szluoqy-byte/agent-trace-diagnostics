"""Fixed per-engine coefficients inherited by R107 from the R50 decisive view.

Source: docs/root-step-replay-params.json, fitted_on_B.decisive. No fitting at runtime.
"""

WEIGHTS = {
    "agentdebugx": {
        "agreement": 0.08174249361105776,
        "alternative": 0.5507717965120684,
        "auxiliary": 0.18348642722840283,
        "checked": 0.39348446078720206,
        "consolidates": 0.5897446333239544,
        "corroborated": 0.35705115465069515,
        "cross_check": -0.1465529368104058,
        "edit": 0.31685799910281637,
        "located_action": 0.06930039129071472,
        "native": -0.1851132105867759,
        "paired": 0.15476446954625525,
        "previous": 0.13912126147165546,
        "primary_change": 0.5634763154371542,
        "replay": 0.07482049479817554,
        "reply": 0.6585873770654042,
        "size": 0.43087185814273155,
        "sole_edit": 0.1024483670164939,
        "strong": 0.17798194534982295
    },
    "chief": {
        "agreement": 0.04900336493433808,
        "alternative": 0.1299363842031662,
        "checked": 0.14170016873402952,
        "consolidates": 0.3148855427737526,
        "corroborated": 0.4504728446387124,
        "cross_check": 0.024189450734485855,
        "edit": 0.31657234135060325,
        "located_action": 0.7506672325745379,
        "native": -0.4558189361641373,
        "paired": 0.2931628794764835,
        "previous": 0.5006662987558851,
        "primary_change": 0.549352628962771,
        "replay": 0.33788069747007093,
        "reply": 0.33630593861698804,
        "size": 0.40517203570133775,
        "sole_edit": 0.18000469556849702,
        "strong": 0.014407918949119582
    },
    "trajdebug": {
        "agreement": 0.28309701010115873,
        "auxiliary": 0.054396255396112765,
        "checked": 0.2571636785396189,
        "consolidates": 0.16438143758083337,
        "corroborated": 0.43643740695643446,
        "edit": 0.17194098405375594,
        "located_action": 0.5066810809566192,
        "native": -0.2538344902340233,
        "previous": 1.411765599279179,
        "primary_change": 0.14086025151031953,
        "reply": 0.2152269258173952,
        "size": 0.20221860409277886,
        "sole_edit": 0.06138988243161064,
        "strong": 0.12385973516625867
    }
}
