# AgentWorkbench — Token-Efficient Engineering Rules

## Core Rules
- Preserve existing architecture, features, and behavior.
- Never rewrite working modules without explicit approval.
- Work incrementally. Only implement the requested scope.
- Prioritize correctness, security, and quality over token savings.

## Read Optimization
- Never read the entire repository by default.
- Start with directory structure and relevant file names.
- Search for exact symbols, functions, classes, and references before opening files.
- Read only files directly related to the current task.
- Inspect dependencies and tests only when necessary.
- Avoid reopening files already inspected unless they have changed.
- Do not repeatedly summarize unchanged code.
- Never perform broad scans without a technical reason.

## Cache Optimization
- Keep system instructions and project rules stable.
- Reuse consistent prompt structure across tasks.
- Avoid repeating repository context in every request.
- Keep task-specific instructions short.
- Do not regenerate large explanations when a concise reference is sufficient.
- Preserve stable prompt prefixes to improve provider prompt-cache opportunities.

## Implementation Rules
- Identify the smallest possible change.
- Explain the intended change briefly before implementation.
- Reuse existing utilities and modules.
- Avoid unnecessary dependencies and duplicated code.
- Run targeted tests first, then relevant regression tests.
- Do not modify unrelated files.

## Reporting
After implementation, report:
1. Files changed.
2. Changes made.
3. Tests executed and results.
4. Known risks or remaining issues.
5. Estimated token/cost impact when available.

## Restrictions
- Never claim tests passed without running them.
- Never skip security checks to save tokens.
- Never invent repository structure or APIs.
- If critical information is missing, inspect only the relevant source or ask first.
- Do not start another phase without explicit instruction.