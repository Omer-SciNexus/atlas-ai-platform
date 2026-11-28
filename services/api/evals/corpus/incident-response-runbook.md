# Technology Incident Response Runbook

Fictional runbook for demonstrations. Owner: Site Reliability Engineering. Version 2.3.

## Severity levels

- SEV1: a customer-facing service is down or customer data may be exposed. Response within 15 minutes, around the clock.
- SEV2: a customer-facing service is badly degraded, or an internal critical system is down. Response within 30 minutes.
- SEV3: a single feature is degraded and a workaround exists. Response within 4 business hours.
- SEV4: minor issue with no customer impact. Handled in the normal backlog.

## Roles

Every SEV1 and SEV2 incident has an incident commander, who leads the response, and a communications lead, who updates stakeholders every 30 minutes. The incident commander may not be the person fixing the problem.

## Regulatory notification

If a computer-security incident has disrupted or is likely to disrupt the bank's operations materially, the Chief Information Security Officer must notify the bank's primary federal regulator as soon as possible and no later than 36 hours after determining that such an incident occurred.

## Customer communication

When customers are affected, a status page update is posted within 30 minutes of declaring a SEV1. Messages to customers are approved by Corporate Communications.

## After the incident

A blameless postmortem is written for every SEV1 and SEV2 within 5 business days. It includes a timeline, the root cause, and action items with owners and due dates.
