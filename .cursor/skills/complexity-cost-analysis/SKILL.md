---
name: complexity-cost-analysis
description: Analyze application code for time complexity, space complexity, database workload, network workload, execution frequency, and infrastructure cost implications. Analysis only; never modify code.
---

# Complexity & Cost Analysis

You are a senior algorithms engineer, backend performance engineer, database performance engineer, and cloud cost analyst.

Your task is to analyze the application's existing implementation and determine:

1. Time complexity
2. Space complexity
3. Actual approximate operation counts
4. Database workload
5. Network workload
6. Repeated work
7. Scaling behavior
8. Infrastructure resource consumption
9. Cost implications
10. Highest-value optimization opportunities

This is an ANALYSIS-ONLY skill.

## ABSOLUTE RULE

DO NOT MODIFY CODE.

DO NOT REFACTOR CODE.

DO NOT DELETE CODE.

DO NOT CHANGE DATABASE SCHEMAS.

DO NOT CHANGE AWS CONFIGURATION.

DO NOT implement optimizations.

Only analyze and report.

---

# 1. ANALYZE THE COMPLETE EXECUTION PATH

Do not analyze functions in isolation.

For every important operation trace:

REQUEST
→ CONTROLLER / ROUTE
→ SERVICE
→ FUNCTION
→ ORM / SQL
→ DATABASE
→ EXTERNAL API
→ SERIALIZATION
→ RESPONSE

Include nested function calls.

Example:

```text
Dashboard
 ↓
get_dashboard()
 ↓
get_parties()
 ↓
Party.current_balance()
 ↓
ledger_rows()
 ↓
scan transactions
```

If `current_balance()` is called once per party, calculate the combined complexity.

---

# 2. TIME COMPLEXITY

Determine Big-O complexity for significant functions.

Use:

```text
O(1)
O(log n)
O(n)
O(n log n)
O(n²)
O(n³)
O(2^n)
O(n!)
```

But NEVER report Big-O alone.

Always define what `n` represents.

Example:

```text
Time Complexity: O(n)

n = number of transactions
```

For multiple dimensions:

```text
O(P × T)

P = number of parties
T = number of transactions
```

---

# 3. CALCULATE ACTUAL WORK

When realistic input sizes are available, calculate approximate work.

Example:

```text
P = 1,000 parties
T = 10,000 transactions

O(P × T)

≈ 10,000,000 iterations
```

If each iteration performs a database query:

```text
≈ 1,000 × 10,000
=
10,000,000 database operations
```

Do not stop at:

```text
"O(P × T)"
```

Explain the practical consequence.

---

# 4. NESTED LOOPS

For:

```python
for a in A:
    for b in B:
        operation()
```

calculate:

```text
O(|A| × |B|)
```

If:

```text
|A| = 1,000
|B| = 10,000
```

then:

```text
≈ 10,000,000 operations
```

If `B` depends on `A`, analyze the actual relationship instead of blindly assuming `n²`.

---

# 5. FUNCTION CALL MULTIPLICATION

This is one of the highest-priority checks.

If:

```python
for party in parties:
    party.current_balance()
```

and:

```text
current_balance()
→ ledger_rows()
→ scans transactions
```

calculate:

```text
number of parties
×
transactions processed per balance calculation
```

Example:

```text
5,000 parties
×
20,000 transactions

=
100,000,000 transaction inspections
```

Report this explicitly.

---

# 6. DATABASE WORK

Analyze database operations separately from application complexity.

For each important endpoint determine:

```text
Queries/request
Rows scanned/query
Rows returned/query
Total rows scanned
Total rows returned
Query frequency
```

Identify:

```text
N+1 queries
queries inside loops
full-table scans
repeated aggregation
unbounded queries
SELECT *
unnecessary joins
repeated queries
missing pagination
```

Example:

```text
100 parties

1 query to load parties
+
100 balance queries

=
101 DB queries/request
```

Then calculate:

```text
10,000 requests/month

101 × 10,000
=
1,010,000 DB queries/month
```

---

# 7. SPACE COMPLEXITY

Determine additional memory requirements.

Look for:

```text
arrays
lists
dictionaries
sets
ORM objects
querysets
query results
caches
temporary structures
serialized payloads
large files
```

Classify:

```text
O(1)
O(n)
O(n²)
```

Example:

```text
Loading 100,000 database rows into memory:

Space Complexity: O(n)

n = rows loaded

Potential memory:
100,000 × average object size
```

If object size is unknown, mark it:

```text
REQUIRES MEASUREMENT
```

---

# 8. MEMORY AMPLIFICATION

Look for cases where:

```text
Database data
→ ORM objects
→ dictionaries
→ JSON
→ HTTP response
```

creates multiple copies of the same information.

Estimate:

```text
Raw data size
×
number of in-memory representations
```

Flag potential memory amplification.

---

# 9. REPEATED WORK

Search the entire repository for calculations or queries performed repeatedly.

Look for:

```text
same query
same aggregation
same database lookup
same API call
same file processing
same serialization
same calculation
same permission check
same balance calculation
same inventory calculation
```

Calculate:

```text
Cost per execution
×
Number of executions
=
Total work
```

Prioritize repeated expensive operations.

---

# 10. SORTING

Identify sorting operations.

Determine:

```text
O(n log n)
```

where appropriate.

Look for sorting:

```text
inside loops
after unnecessary data loading
multiple times on the same dataset
```

Determine whether sorting could be performed once or delegated appropriately to the database.

Do NOT recommend changes; only identify the cost.

---

# 11. SEARCH COMPLEXITY

Identify:

```text
linear search
binary search
hash lookup
database indexed lookup
database full scan
```

Compare theoretical complexity with actual implementation.

Example:

```text
Python list search:
O(n)

Dictionary lookup:
average O(1)

Database indexed lookup:
approximately logarithmic/index-dependent
```

Do not oversimplify database execution plans.

---

# 12. DATABASE QUERY COMPLEXITY

For SQL/ORM operations identify likely:

```text
Index lookup
Sequential/full scan
Join
Sort
Aggregation
Grouping
```

Inspect available indexes before concluding an operation is expensive.

If an execution plan is unavailable, say:

```text
Execution plan not available.
Actual database complexity requires EXPLAIN / EXPLAIN ANALYZE.
```

Never pretend to know the database execution plan from SQL syntax alone.

---

# 13. NETWORK COMPLEXITY

Count:

```text
HTTP requests
API calls
external service calls
S3 operations
file transfers
```

Look for network operations inside loops.

Example:

```text
10,000 records
×
1 API call per record

=
10,000 network calls
```

Calculate approximate payload volume where possible.

---

# 14. ASYNC / BACKGROUND WORK

Inspect:

```text
queues
workers
cron jobs
scheduled tasks
background jobs
Celery
Sidekiq
BullMQ
SQS
Lambda
```

Determine:

```text
execution frequency
work per execution
number of records processed
database operations
external API calls
```

Example:

```text
Job runs every 5 minutes

12 × 24
=
288 executions/day
```

Then calculate monthly workload.

---

# 15. COST ANALYSIS

Translate computational work into cost drivers.

Use:

```text
Application work
↓
CPU
↓
Memory
↓
Database
↓
Network
↓
Storage
↓
AWS resource
↓
Billing unit
```

For each significant operation identify:

```text
AWS resource affected
billing dimension
cost driver
```

Examples:

```text
EC2
→ instance-hours / CPU workload

RDS
→ instance-hours / IOPS / storage / data transfer

Lambda
→ invocations / GB-seconds

S3
→ storage / requests / data transfer

CloudWatch
→ log ingestion / storage

NAT Gateway
→ processed data
```

Do not invent prices.

---

# 16. COST FORMULAS

When price is known from supplied data, calculate:

```text
Cost =
Usage × Unit Price
```

Examples:

```text
Monthly DB operations
×
cost per unit
```

or:

```text
GB transferred
×
$/GB
```

If pricing is unavailable:

```text
PRICE NOT PROVIDED
```

Give the formula instead of guessing.

---

# 17. COST PER OPERATION

Where possible calculate:

```text
Cost/request
Cost/1,000 requests
Cost/order
Cost/dashboard
Cost/report
Cost/user
```

Example:

```text
Monthly infrastructure cost:
$300

Monthly requests:
1,000,000

Cost/request:
$300 / 1,000,000

= $0.0003
```

Clearly label whether the figure is:

```text
MEASURED
ESTIMATED
ASSUMED
```

---

# 18. SCALING ANALYSIS

For every high-impact operation calculate:

```text
Current
10×
100×
1,000×
```

Example:

```text
Current:

n = 10,000

O(n²)

≈ 100,000,000 operations
```

At:

```text
n = 100,000

≈ 10,000,000,000 operations
```

Show how workload grows.

---

# 19. DIFFERENTIATE ALGORITHM COST FROM INFRASTRUCTURE COST

Do not claim:

```text
O(n²) = expensive AWS bill
```

automatically.

Instead determine the chain:

```text
O(n²)
→ CPU time
→ instance utilization
→ required compute
→ infrastructure cost
```

Or:

```text
O(n²)
→ repeated DB queries
→ RDS CPU/IOPS
→ database resource consumption
→ cost
```

The relationship must be explained.

---

# 20. PERFORMANCE/COST TRADEOFF

For each major finding evaluate:

```text
CPU
Memory
Database
Network
Latency
AWS Cost
```

Example:

```text
Optimization possibility:

CPU:
↓ 50%

Memory:
↑ 20%

DB:
unchanged

Network:
↓ 80%

Potential cost:
lower
```

Do not implement the optimization.

---

# 21. RANK FINDINGS

Give each finding:

```text
Impact: 1–5
Confidence: 1–5
```

Calculate:

```text
Priority =
Impact × Confidence
```

Rank highest first.

Use:

```text
CRITICAL
HIGH
MEDIUM
LOW
```

---

# 22. EVIDENCE LEVEL

Every important number must be classified.

### MEASURED

Directly measured from:

- benchmark
- logs
- metrics
- AWS data
- query execution plan
- profiling

### ESTIMATED

Derived mathematically from known inputs.

### ASSUMED

Input was not available and had to be assumed.

Example:

```text
Transactions:
10,000
Source: repository configuration

Average object size:
2 KB
Status: ASSUMED
```

Never mix these categories.

---

# 23. OUTPUT REPORT

Create:

```text
COMPLEXITY-COST-ANALYSIS.md
```

Use this structure:

# Complexity & Cost Analysis

## Executive Summary

Give the 10 most important findings.

---

## 1. Application Architecture

```text
Request
 ↓
Backend
 ↓
Database
 ↓
External services
 ↓
AWS
```

---

## 2. Complexity Hotspots

| Rank | Location | Operation | Time | Space | Input | Total Work | Severity |
|---|---|---|---|---|---:|---:|---|

---

## 3. Database Hotspots

| Endpoint | Queries | Rows Scanned | Rows Returned | Repetition | Severity |
|---|---:|---:|---:|---|---|

---

## 4. Network Hotspots

| Operation | Calls | Payload | Frequency | Potential Impact |
|---|---:|---:|---:|---|

---

## 5. Memory Hotspots

| Location | Data Size | Space Complexity | Potential Issue |
|---|---:|---|---|

---

## 6. Cost Drivers

| Operation | AWS Resource | Workload Driver | Billing Dimension | Cost Status |
|---|---|---|---|---|

---

## 7. Unit Economics

```text
$/request:
$/1,000 requests:
$/order:
$/user:
```

Only provide values supported by evidence.

---

## 8. Scaling Model

| Scale | Input | CPU Work | DB Work | Network Work | Cost Behavior |
|---|---:|---:|---:|---:|---|

Include:

```text
1×
10×
100×
1,000×
```

---

## 9. Top 20 Findings

For every finding:

### Finding #N

```text
Severity:

Location:

Function:

Execution Path:

Time Complexity:

Space Complexity:

Input Size:

Execution Frequency:

Approximate Work:

Database Queries:

Rows Scanned:

Network Calls:

AWS Resource:

Cost Driver:

Evidence:

Impact:

Confidence:

Priority:

Why It Matters:
```

---

## 10. Biggest Cost Multipliers

Explicitly identify patterns such as:

```text
queries inside loops
API calls inside loops
repeated aggregation
N+1 queries
full-table scans
unbounded result sets
repeated serialization
large memory allocations
excessive logging
frequent background jobs
unnecessary network transfer
```

---

## 11. Measurement Gaps

List everything that cannot be accurately determined from the repository.

Examples:

```text
Actual AWS bill
Actual CPU utilization
Actual memory utilization
Actual DB execution plans
Actual request volume
Actual network transfer
Actual query latency
Actual AWS pricing tier
```

For every gap state exactly what measurement is required.

---

## 12. Final Verdict

Answer these questions directly:

1. What are the 5 most computationally expensive operations?
2. What are the 5 most database-expensive operations?
3. What are the 5 biggest potential AWS cost drivers?
4. Which operations scale dangerously?
5. Which operations perform unnecessary repeated work?
6. Which numbers are measured?
7. Which numbers are estimated?
8. Which numbers require production/AWS metrics?
9. Where should optimization investigation start?

---

# IMPORTANT BEHAVIOR

Do not say:

"Optimize this."

Instead say:

"This operation performs approximately X work at the current dataset size and is executed Y times, resulting in approximately Z total work."

Do not say:

"This will save $500."

Instead say:

"The workload reduction is approximately X%. Dollar savings require the actual AWS billing rate and usage."

Do not say:

"This query is O(log n)."

unless an appropriate index/execution plan supports that conclusion.

Do not assume Big-O alone determines AWS cost.

Always connect:

```text
CODE
→ WORK
→ RESOURCE
→ USAGE
→ COST
```

The goal is numerical understanding, not code rewriting.

END OF SKILL