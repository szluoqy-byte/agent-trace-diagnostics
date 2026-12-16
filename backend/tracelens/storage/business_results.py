"""Business verdicts are editable inputs with a frozen copy per diagnosis."""


def business_snapshot_sql(data):
    return f"""json_object(
        'outcome', json_extract({data},'$.outcome'),
        'outcome_deviation', COALESCE(json_extract({data},'$.outcome_deviation'),''),
        'business_revision', COALESCE(json_extract({data},'$.business_revision'),0)
    )"""


def job_input_sql(data, frozen):
    """Use the same business snapshot for eligibility checks and the queued job."""
    return f"""COALESCE({frozen},{business_snapshot_sql(data)}) AS business_input,
               json_extract({data},'$.linear_error') AS linear_error"""


def outdated_business_sql(snapshot, data):
    return f"""({snapshot} IS NOT NULL AND
        (json_extract({snapshot},'$.outcome') IS NOT json_extract({data},'$.outcome')
         OR json_extract({snapshot},'$.business_revision') != COALESCE(json_extract({data},'$.business_revision'),0)
         OR json_extract({snapshot},'$.outcome_deviation') IS NOT COALESCE(json_extract({data},'$.outcome_deviation'),'')))"""


def with_analysis_business(trace, job):
    snapshot = job.get("business_input")
    return {**trace, "data": {**trace["data"], **snapshot}} if snapshot else trace
