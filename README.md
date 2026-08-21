# Comprehensive Script Documentation

## Table of Contents
1. [export_assets_schema_with_icons.py](#1-export_assets_schema_with_iconspy)
2. [fast_delete_assets_object_types.py](#2-fast_delete_assets_object_typespy)
3. [guid_replacer.py](#3-guid_replacerpy)
4. [sync_icons_schema.py](#4-sync_icons_schemaPy)
5. [backup_restore_assets_data.py](#5-backup_restore_assets_datapy)

---

## 1. export_assets_schema_with_icons.py

### What It Does
Exports a complete Jira Service Management (JSM) Assets Cloud schema definition along with all associated object type icons in multiple sizes. Creates a local backup/documentation of your Assets schema including icon files and metadata.

### How It Does It
1. **Authentication**: Uses Basic Auth (base64-encoded email:token) to access Atlassian APIs
2. **Workspace Discovery**: Queries the site-scoped Assets workspace endpoint to get the workspace ID
3. **Object Type Retrieval**: Fetches all object types in flat (non-hierarchical) structure from the schema
4. **Icon Download**: For each object type with an icon:
   - Downloads two sizes (16px and 48px) as PNG files
   - Stores them locally with sanitized filenames
   - Falls back to remote URLs if download fails
5. **Attribute Collection**: Retrieves all attributes defined for each object type
6. **JSON Export**: Writes a comprehensive manifest containing:
   - Schema metadata (site, workspace ID, schema ID, export timestamp)
   - All object types with attributes
   - Local and remote icon references

### How to Run It

#### Prerequisites
```bash
pip install httpx
```

#### Basic Usage
```bash
python export_assets_schema_with_icons.py \
  --site "yourcompany.atlassian.net" \
  --schema-id 27 \
  --email you@company.com \
  --pat-token YOUR_PAT_TOKEN
```

#### Command-Line Arguments
- `--site` (required): Your Atlassian site domain (e.g., `yourcompany.atlassian.net`)
- `--schema-id` (required): The numeric ID of the Assets schema to export
- `--email` (required): Atlassian account email address
- `--pat-token` (required): [Personal Access Token (PAT)](https://support.atlassian.com/atlassian-account/docs/manage-api-tokens-for-your-atlassian-account/)
- `--out-dir` (optional): Output directory (default: `./assets-schema-export`)
- `--dry-run` (optional): Preview without downloading icons or writing files

#### Example with Dry-Run
```bash
python export_assets_schema_with_icons.py \
  --site "mycompany.atlassian.net" \
  --schema-id 42 \
  --email admin@mycompany.com \
  --pat-token AaBbCcDdEeFfGgHh \
  --out-dir ./my-schema-backup \
  --dry-run
```

#### Output Structure
```
assets-schema-export/
├── schema_with_icons.json          # Main manifest file
└── icons/
    ├── users__uuid_16.png
    ├── users__uuid_48.png
    ├── groups__uuid_16.png
    └── groups__uuid_48.png
```

#### Output JSON Structure
```json
{
  "site": "yourcompany.atlassian.net",
  "workspaceId": "12345...",
  "schemaId": "27",
  "exportedAt": "2026-04-06T10:30:45Z",
  "objectTypes": [
    {
      "id": "101",
      "name": "User",
      "description": "...",
      "parentObjectTypeId": null,
      "icon": {
        "id": "uuid-1234",
        "name": "Person Icon",
        "url16": "users__uuid-1234_16.png",
        "url48": "users__uuid-1234_48.png"
      },
      "attributes": [...]
    }
  ]
}
```

---

## 2. fast_delete_assets_object_types.py

### What It Does
**DESTRUCTIVE**: Bulk-deletes all object types from an Assets schema using intelligent parallel deletion with dependency-aware wave processing. Designed for fast, safe removal while respecting parent-child relationships.

### How It Does It

1. **Dependency Analysis**:
   - Calculates depth of each object type in the hierarchy (root=0, children+=1)
   - Builds deletion waves from deepest (children) to root (parents)
   - Ensures children are deleted before parents to avoid constraint violations

2. **Parallel Deletion**:
   - Processes each wave with bounded concurrency (configurable, default 16 workers)
   - Implements exponential backoff retry strategy: 1s, 2s, 4s, 8s
   - Respects HTTP 429 rate-limiting with `Retry-After` header

3. **Error Handling**:
   - Distinguishes between fatal errors (auth, permissions, constraints) and transient errors
   - Can continue on errors or fail-fast at user's choice
   - Logs detailed status for each deletion attempt

4. **Visualization**:
   - Displays deletion plan in rich table format before execution
   - Shows waves, type IDs, names, and parent relationships
   - Provides clear success/failure summary at the end

### How to Run It

#### Prerequisites
```bash
pip install httpx anyio rich
```

#### Interactive Mode (Prompts for Missing Args)
```bash
python fast_delete_assets_object_types.py \
  --schema-id 27
```
Will prompt for: site, email, API token interactively (token input hidden)

#### Full Command-Line Mode
```bash
python fast_delete_assets_object_types.py \
  --site "yourcompany.atlassian.net" \
  --schema-id 27 \
  --email admin@company.com \
  --pat-token AaBbCcDdEeFfGgHh \
  --max-workers 16 \
  --dry-run
```

#### Command-Line Arguments
- `--site`: Atlassian site domain
- `--schema-id`: Schema ID to delete from
- `--email`: Account email
- `--pat-token`: Personal Access Token
- `--max-workers` (optional): Parallel workers per wave (default: 16, max 50 recommended)
- `--dry-run` (optional): Show plan without deleting
- `--continue-on-error` (optional): Keep going despite errors (default: true)
- `--fail-fast` (optional): Stop on first error (overrides continue-on-error)
- `--log-level` (optional): DEBUG, INFO, WARN, ERROR (default: INFO)

#### Example: Safe Preview
```bash
python fast_delete_assets_object_types.py \
  --site "test.atlassian.net" \
  --schema-id 5 \
  --email test@test.com \
  --pat-token token123 \
  --dry-run \
  --log-level DEBUG
```

#### Example: Aggressive Parallel Deletion
```bash
python fast_delete_assets_object_types.py \
  --site "staging.atlassian.net" \
  --schema-id 10 \
  --email admin@staging.com \
  --pat-token token456 \
  --max-workers 32 \
  --fail-fast
```

#### Output Example
```
Wave 1/3: deleting 8 type(s) …
[2026-04-06T10:30:45Z] [INFO] Delete: [201] 'Attribute'
[2026-04-06T10:30:45Z] [INFO] OK [201] Deleted

Summary: status=SUCCESS, deleted=24, errors=0, total=24
```

---

## 3. guid_replacer.py

### What It Does
Automatically converts cryptic GUID-based references (`cmdb::externalId/uuid`) in Assets schema JSON files to human-readable names. Transforms opaque exported schema definitions into maintainable, version-controllable documents that can be synchronized across Atlassian instances via the Assets import/mapping API.

### Why It's Needed

**The Problem**: Atlassian JSM Assets Cloud does not provide a built-in schema promotion mechanism (sandbox → production). When you export a schema definition, all internal references are stored as GUIDs (`cmdb::externalId/[uuid]`), making them:
- Difficult to understand and maintain manually
- Impossible to sync reliably across sites without a translation layer
- Hard to version-control or document

**The Critical Use Case: External Source Imports**

This script is **essential** when working with Assets **External Source Imports**. Unlike UI-based schema creation, external source imports cannot be fully configured through the UI—import mappings can **only** be defined programmatically via the `/mapping` endpoint PATCH operation.

When importing data from an external source (e.g., ServiceNow, another CMDB, CSV/API feed), you must:
1. Define the schema structure (object types, attributes)
2. Define the mappings (which source fields map to which Assets attributes)

**Both must be combined in a single JSON payload** sent to:
```
PATCH /jsm/assets/workspace/{workspace_id}/v1/importsource/{import_id}/mapping
```

The UUID problem makes this impossible to manage manually: You cannot maintain import mappings as code or version control them when they contain opaque GUIDs. You cannot reliably replicate the same import configuration across sandbox/staging/production or across multiple Atlassian instances.

**The Solution**: This script enables a sustainable external source import workflow:

1. **Export** your sandbox schema with `export_assets_schema_with_icons.py`
2. **Humanize** the JSON export using `guid_replacer.py` to replace all GUIDs with semantic names
3. **Add mappings** to the cleaned JSON file (define which source fields → Assets attributes)
4. **Maintain** the complete JSON (schema + mappings) as source-of-truth in version control
5. **Deploy** to any environment (prod, other sandbox, cross-tenant) by PATCH-ing the same JSON to the `/mapping` endpoint
6. **Replicate** the same external source integration configuration across multiple sites consistently

Without this translation, external source imports become:
- Locked to a single instance (GUIDs are instance-specific)
- Impossible to version-control or audit
- Unreproducible across sandbox → prod promotion or multi-tenant deployments
- Unrecoverable if the original configuration is lost

With it, you have a **declarative, portable, auditable, CI/CD-friendly external import definition**.

### How It Does It

1. **GUID Extraction**:
   - Scans JSON for all `cmdb::externalId/` references
   - Extracts UUIDs using regex pattern matching
   - Handles orphaned references in addition to object types and attributes

2. **Semantic Name Generation**:
   - **Object Types**: `cmdb-{object_name}` (e.g., `cmdb-users`, `cmdb-hardware`)
     - Derived from the human-readable `name` field of each object type
   - **Attributes**: `{object_type}-{attribute_name}` (e.g., `users-email`, `hardware-serial-number`)
     - Scoped to their parent object type for clarity and uniqueness
   - **Orphaned References**: `cmdb-ref-{first-8-digits}` (fallback)
     - For GUIDs with no human-readable context
   - Ensures uniqueness by appending numeric counters when name collisions occur

3. **Two-Pass Processing**:
   - **Pass 1**: Extract named object types and their attributes in hierarchy order
   - **Pass 2**: Collect any remaining GUIDs (references, unmapped IDs, etc.) to ensure complete coverage

4. **Verification & Safety**:
   - Confirms all GUIDs in original file are accounted for in the mapping
   - Reports any GUIDs remaining in output file (should be zero)
   - Preserves original file intact, creates new `_cleaned` version
   - Prompts for user confirmation before performing replacements

### Complete Workflow for External Source Imports

The end-to-end process leverages these scripts together with version control and CI/CD:

#### **Step 1: Export Visually-Designed Schema from Sandbox**

Design your schema **structure** (object types, attributes) visually in Assets UI in sandbox, then export it:

**Note**: Import mappings (which source fields → Assets attributes) cannot be configured via UI—they must be added to the JSON after humanization. This is a key reason guid_replacer is essential; readable field names make it practical to hand-edit mappings.

```bash
# Using GET endpoint to retrieve the existing schema+mapping
curl -X GET \
  "https://api.atlassian.com/jsm/assets/workspace/<workspace_id>/v1/importsource/<import_id>/schema-and-mapping" \
  -H "Authorization: Basic $(echo -n 'email:pat_token' | base64)" \
  -H "Accept: application/json" \
  > schema_export.json
```

Or via Postman:
- Method: `GET`
- URL: `https://api.atlassian.com/jsm/assets/workspace/{ws_id}/v1/importsource/{import_id}/schema-and-mapping`
- Auth: Basic Auth (email + PAT token)
- Save response to `schema_export.json`

#### **Step 2: Humanize GUIDs using guid_replacer**

Convert the opaque GUID-based export into human-readable, maintainable JSON:

```bash
python guid_replacer.py schema_export.json
# Output: schema_export_cleaned.json
```

Review the cleaned JSON and verify all GUIDs were replaced with semantic names.

#### **Step 3: Delete Original Schema from Sandbox (Optional)**

Once you have the cleaned version, optionally clean up the original GUID-based schema:

```bash
# Option A: Using fast_delete_assets_object_types.py
python fast_delete_assets_object_types.py \
  --site "sandbox.atlassian.net" \
  --schema-id <schema_id> \
  --email admin@sandbox.com \
  --pat-token YOUR_PAT_TOKEN \
  --dry-run  # Review first

# Option B: Manual UI deletion via Assets UI
# Navigate to schema settings → Delete all object types
```

**Why**: Removes the GUID-based version, leaving only the human-readable cleaned version as source-of-truth.

#### **Step 4: Import Cleaned Schema to Sandbox and Production**

Apply the humanized schema with mappings to any environment via the **only method for import mappings**: the `/mapping` endpoint PATCH:

```bash
# Deploy to sandbox first (test environment)
curl -X PATCH \
  "https://api.atlassian.com/jsm/assets/workspace/<sandbox_ws_id>/v1/importsource/<import_id>/mapping" \
  -H "Authorization: Basic $(echo -n 'sandbox_email:sandbox_pat_token' | base64)" \
  -H "Content-Type: application/json" \
  -d @schema_export_cleaned.json

# Deploy to production (exact same JSON)
curl -X PATCH \
  "https://api.atlassian.com/jsm/assets/workspace/<prod_ws_id>/v1/importsource/<import_id>/mapping" \
  -H "Authorization: Basic $(echo -n 'prod_email:prod_pat_token' | base64)" \
  -H "Content-Type: application/json" \
  -d @schema_export_cleaned.json
```

Or use Postman for each environment:
- Method: `PATCH`
- URL: `https://api.atlassian.com/jsm/assets/workspace/{ws_id}/v1/importsource/{import_id}/mapping`
- Auth: Basic Auth (environment-specific email + PAT token)
- Body: raw JSON → `schema_export_cleaned.json`

#### **Step 5: Maintain in Version Control + CI/CD**

Store the cleaned JSON in Git and automate promotion:

```bash
git add schema_export_cleaned.json
git commit -m "Import schema: add incident type with title/description mapping"
git push
```

**CI/CD Pipeline Example** (GitHub Actions):
```yaml
name: Deploy Assets Schema

on:
  push:
    paths:
      - 'assets-schema/schema_export_cleaned.json'
    branches:
      - main

jobs:
  deploy:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v3
      
      - name: Deploy to Production
        run: |
          curl -X PATCH \
            "https://api.atlassian.com/jsm/assets/workspace/${{ secrets.PROD_WS_ID }}/v1/importsource/${{ secrets.PROD_IMPORT_ID }}/mapping" \
            -H "Authorization: Basic $(echo -n '${{ secrets.PROD_EMAIL }}:${{ secrets.PROD_PAT_TOKEN }}' | base64)" \
            -H "Content-Type: application/json" \
            -d @assets-schema/schema_export_cleaned.json
```

### **Complete Workflow Diagram**

```mermaid
graph TD
    A["🏗️ SANDBOX Dev<br/>Visual Schema Design<br/>in Assets UI<br/>- Object types<br/>- Attributes<br/><br/>⚠️ Mappings added later<br/>in JSON only"] -->|"STEP 1"| B["📥 Export Schema<br/>GET /schema-and-mapping<br/><br/>Output: schema_export.json<br/>(Contains GUIDs)"]
    
    B -->|"STEP 2"| C["🔄 Run guid_replacer.py<br/><br/>Output: schema_export_cleaned.json<br/>(Human-readable semantic names)"]
    
    C -->|"STEP 3<br/>Optional"| D["🗑️ Delete Original Schema<br/>fast_delete_assets_object_types.py<br/>or manual UI deletion<br/><br/>Removes GUID-based version"]
    
    D -->|"STEP 4"| E["🌱 SANDBOX Deploy<br/>PATCH /mapping<br/>- Apply schema<br/>- Test imports"]
    D -->|"STEP 4"| F["🚀 PRODUCTION Deploy<br/>PATCH /mapping<br/>- Apply schema<br/>- Live imports"]
    
    D -->|"STEP 4"| G["🌍 CROSS-TENANT<br/>PATCH /mapping<br/>- Other instances<br/>- Same JSON everywhere"]
    
    E -->|"Success ✓"| H["📊 Git + Version Control<br/>Commit schema_export_cleaned.json<br/><br/>git add schema_export_cleaned.json<br/>git commit -m 'Add incident schema'<br/>git push origin main"]
    F -->|"Success ✓"| H
    G -->|"Success ✓"| H
    
    H -->|"STEP 5"| I["🤖 CI/CD Automation<br/>GitHub Actions / GitLab CI<br/>- Auto-deploy on push<br/>- PR review before merge<br/>- Rollback via Git history"]
    
    I -->|"Continuous Sync"| J["✅ All Environments In Sync<br/>Sandbox = Staging = Production<br/>= All Cross-Tenant Instances<br/><br/>Single source-of-truth<br/>in Git"]
    
    style A fill:#e1f5ff
    style C fill:#fff3e0
    style E fill:#c8e6c9
    style F fill:#ffcdd2
    style G fill:#f3e5f5
    style H fill:#fff9c4
    style I fill:#f1f8e9
    style J fill:#c8e6c9
```

### **Key Advantages of This Workflow**

| Aspect | Without guid_replacer | With guid_replacer |
|--------|----------------------|-------------------|
| **Maintainability** | Opaque GUID references | ✅ Human-readable semantic names |
| **Version Control** | ✅ Technically possible | ✅ Possible + readable |
| **Git Diffs** | UUID changes (meaningless) | ✅ Semantic changes (clear) |
| **Human Code Review** | ❌ Impractical—can't understand PRs | ✅ Practical—reviewers understand changes |
| **Audit Trail** | ✅ Possible, but UUID-based (opaque) | ✅ Semantic + meaningful |
| **Reproducibility** | ✅ Deploy same JSON everywhere | ✅ Deploy same JSON everywhere |
| **Sandbox → Prod** | ✅ Same JSON via PATCH | ✅ Same JSON via PATCH |
| **Multi-tenant Sync** | ✅ Same JSON across instances | ✅ Same JSON across instances |
| **Disaster Recovery** | ✅ Restore from Git | ✅ Restore from Git |
| **CI/CD Pipeline** | ✅ Technically possible | ✅ Possible + auditable |
| **Infrastructure-as-Code** | ❌ Not practical—unreadable | ✅ Practical—human-maintainable |

### **Why Readability Matters**

Without `guid_replacer`, you **can** technically store schema JSON in Git and automate deployment, but:

```diff
- "externalId": "cmdb::externalId/a1b2c3d4-5678-90ab-cdef-1234567890ab"
+ "externalId": "cmdb::externalId/e5f6g7h8-90ab-cdef-1234567890ab-abcd"
```

**What changed?** No one knows. PR reviewers cannot understand if this is:
- A field rename?
- An attribute deletion?
- A schema restructuring?
- A mapping change?

With `guid_replacer`:

```diff
- "externalId": "incident-title",
+ "externalId": "incident-severity"
```

**What changed?** Crystal clear. Reviewers immediately see that "title" attribute was replaced with "severity" attribute. PRs become auditable and meaningful.

**Bottom Line**: Without this workflow, external source imports are instance-locked, manual, and unreproducible. With it, they become declarative **infrastructure-as-code with human-reviewable Git history**.

### How to Run It

#### Prerequisites
None (uses only Python stdlib)

#### Basic Usage
```bash
python guid_replacer.py schema.json
```

#### Process Flow
1. Loads JSON file and extracts GUID mappings
2. Displays detected object types and attributes
3. Shows summary of all GUID→name mappings
4. Prompts for confirmation
5. Performs replacements and writes `schema_cleaned.json`
6. Verifies completeness (reports remaining unmapped GUIDs)

#### Example Output
```
Loading JSON file: my_schema.json
Extracting GUID mappings...

Object Type: User -> cmdb-user
  Attribute: Email -> users-email
  Attribute: Department -> users-department
Object Type: Hardware -> cmdb-hardware
  Attribute: Serial Number -> hardware-serial-number
  Attribute: Purchase Date -> hardware-purchase-date

Found 15 GUID mappings to replace

Summary of mappings:
  a1b2c3d4-... -> cmdb-user
  e5f6g7h8-... -> users-email
  ...

Proceed with replacing 15 GUIDs? (y/N): y

Completed! Made 15 replacements.
Original file preserved: my_schema.json
Clean file created: my_schema_cleaned.json

✅ Success! All GUIDs have been replaced with human-readable names.
```

#### Naming Convention Rules

| Type | Pattern | Example |
|------|---------|---------|
| Object Type | `cmdb-{name}` | `cmdb-users`, `cmdb-hardware-assets` |
| Attribute | `{object}-{attr}` | `users-email`, `hardware-serial-number` |
| Orphaned Reference | `cmdb-ref-{prefix}` | `cmdb-ref-a1b2c3d4` |

#### Input JSON Structure
```json
{
  "objectTypes": [
    {
      "name": "User",
      "externalId": "cmdb::externalId/a1b2c3d4-...",
      "attributes": [
        {
          "name": "Email",
          "externalId": "cmdb::externalId/e5f6g7h8-..."
        }
      ]
    }
  ]
}
```

#### Output JSON Structure
```json
{
  "objectTypes": [
    {
      "name": "User",
      "externalId": "cmdb-user",
      "attributes": [
        {
          "name": "Email",
          "externalId": "users-email"
        }
      ]
    }
  ]
}
```

#### Uniqueness Handling
If two object types have the same base name:
```
User → cmdb-user
User (duplicate) → cmdb-user-2
User (another) → cmdb-user-3
```

### Using the Cleaned JSON with Assets Import API

Once you have a cleaned, humanized schema JSON, you can apply it to any Assets instance via the **only supported method for external source imports**: the `/mapping` endpoint PATCH operation.

**Important**: The payload must contain **both the schema definition AND the import mappings**. The structure should be:

```json
{
  "objectTypes": [
    {
      "name": "Incident",
      "externalId": "cmdb-incident",
      "attributes": [
        {
          "name": "Title",
          "externalId": "incident-title"
        },
        {
          "name": "Description",
          "externalId": "incident-description"
        }
      ]
    }
  ],
  "mappings": [
    {
      "sourceFieldPath": "title",
      "targetAttributeExternalId": "incident-title"
    },
    {
      "sourceFieldPath": "description",
      "targetAttributeExternalId": "incident-description"
    }
  ]
}
```

Deploy to production using curl:
```bash
curl -X PATCH \
  "https://api.atlassian.com/jsm/assets/workspace/<workspace_id>/v1/importsource/<import_id>/mapping" \
  -H "Authorization: Basic $(echo -n 'email:pat_token' | base64)" \
  -H "Content-Type: application/json" \
  -d @schema_with_mappings.json
```

Or using Python:
```python
import httpx
import json
import base64

# Load cleaned schema + mappings
with open("schema_with_mappings.json") as f:
    payload = json.load(f)

# Send to production (or any other instance)
token = base64.b64encode(f"email:pat_token".encode()).decode()
headers = {
    "Authorization": f"Basic {token}",
    "Content-Type": "application/json"
}

async with httpx.AsyncClient(headers=headers) as client:
    r = await client.patch(
        f"https://api.atlassian.com/jsm/assets/workspace/{ws_id}/v1/importsource/{import_id}/mapping",
        json=payload
    )
    print(f"Import mapping applied: {r.status_code}")
    if r.status_code != 200:
        print(f"Error: {r.text}")
```

**Critical Benefits for External Source Imports**:
- **Version Control**: Track both schema AND mappings together as code
- **No UI Dependency**: Mappings can ONLY be defined via this endpoint—no manual UI configuration needed
- **Audit Trail**: See exactly what changed between versions
- **CI/CD Integration**: Automate external import deployment to production
- **Disaster Recovery**: Rebuild import configuration from JSON source-of-truth
- **Cross-Tenant Sync**: Deploy identical imports across multiple Atlassian instances (sandbox → prod, multi-tenant)
- **Reproducibility**: Every environment has the exact same schema and mappings—no drift

---

## 4. sync_icons_schema.py

### What It Does
Synchronizes object type icons from a source Assets schema to a destination schema by matching object types by name. Enables icon/branding consistency across multiple schemas or instances without manual re-uploading.

### How It Does It

1. **Schema Discovery**:
   - Authenticates to both source and destination Atlassian sites
   - Discovers workspace IDs for each site
   - Lists all object types in both schemas

2. **Matching Strategy**:
   - Matches object types by name (optional case-insensitive matching)
   - Identifies which source icons should be copied to destination
   - Detects missing object types, missing icons, and icon mismatches

3. **Sync Planning**:
   - Generates action plan with categories:
     - `UPDATE`: Icon will be updated (different from current)
     - `SKIP`: Icon already matches (unless `--force` used)
     - `SKIP_NO_SRC_ICON`: Source type has no icon
     - `MISSING_DST`: Destination type doesn't exist

4. **Parallel Execution**:
   - Uses bounded concurrency (default 12 workers)
   - Minimal API payload: only updates `iconId` field
   - Implements retry backoff: 0s, 1s, 2s, 4s, 8s
   - Respects rate-limiting with Retry-After header

5. **HTTP Tracing** (Optional):
   - With `--trace-http`, logs all HTTP requests/responses
   - Useful for debugging permission or constraint issues

### How to Run It

#### Prerequisites
```bash
pip install httpx anyio rich
```

#### Interactive Mode (Prompts for Credentials)
```bash
python sync_icons_schema.py
```
Prompts for: source site, source schema ID, source credentials, destination site, destination schema ID, destination credentials

#### Full Command-Line Mode
```bash
python sync_icons_schema.py \
  --src-site "source.atlassian.net" \
  --src-schema-id 27 \
  --src-email admin@source.com \
  --src-token SOURCE_TOKEN \
  --dst-site "dest.atlassian.net" \
  --dst-schema-id 42 \
  --dst-email admin@dest.com \
  --dst-token DEST_TOKEN \
  --dry-run
```

#### Command-Line Arguments
- `--src-site`: Source site domain
- `--src-schema-id`: Source schema ID
- `--src-email`: Source account email
- `--src-token`: Source Personal Access Token (PAT)
- `--dst-site`: Destination site domain
- `--dst-schema-id`: Destination schema ID
- `--dst-email`: Destination account email
- `--dst-token`: Destination Personal Access Token (PAT)
- `--ignore-case` (optional): Case-insensitive name matching
- `--force` (optional): Update even if icon IDs already match
- `--max-workers` (optional): Parallel updates (default: 12)
- `--dry-run` (optional): Show plan without updating
- `--continue-on-error` (optional): Keep going despite errors (default: true)
- `--fail-fast` (optional): Stop on first error
- `--log-level` (optional): DEBUG, INFO, WARN, ERROR (default: INFO)
- `--trace-http` (optional): Log all HTTP requests/responses for debugging

#### Example: Safe Preview
```bash
python sync_icons_schema.py \
  --src-site "prod.atlassian.net" \
  --src-schema-id 10 \
  --src-email admin@prod.com \
  --src-token prod_token \
  --dst-site "staging.atlassian.net" \
  --dst-schema-id 5 \
  --dst-email admin@staging.com \
  --dst-token staging_token \
  --dry-run
```

#### Example: Force Update with Debug Logging
```bash
python sync_icons_schema.py \
  --src-site "main.atlassian.net" \
  --src-schema-id 100 \
  --src-email admin@main.com \
  --src-token main_token \
  --dst-site "backup.atlassian.net" \
  --dst-schema-id 100 \
  --dst-email admin@backup.com \
  --dst-token backup_token \
  --force \
  --log-level DEBUG
```

#### Example: With HTTP Tracing (Debugging)
```bash
python sync_icons_schema.py \
  --src-site "test.atlassian.net" \
  --src-schema-id 1 \
  --src-email tester@test.com \
  --src-token test_token \
  --dst-site "test2.atlassian.net" \
  --dst-schema-id 2 \
  --dst-email tester@test2.com \
  --dst-token test2_token \
  --log-level DEBUG \
  --trace-http \
  --max-workers 4
```

#### Output Example
```
Icon sync plan (source → destination)
┌───────────────┬──────────────┬──────────────┬────────────┬─────────────┐
│ Action        │ Type name    │ Source iconId│ Dest typeId│ Curr dest   │
├───────────────┼──────────────┼──────────────┼────────────┼─────────────┤
│ UPDATE        │ User         │ icon-123     │ 101        │ icon-456    │
│ SKIP          │ Group        │ icon-789     │ 102        │ icon-789    │
│ MISSING_DST   │ Hardware     │ icon-abc     │ -          │ -           │
│ SKIP_NO_SRC   │ Old Type     │ None         │ 103        │ icon-xyz    │
└───────────────┴──────────────┴──────────────┴────────────┴─────────────┘

Summary: status=SUCCESS, updated=1, errors=0, planned=1
```

#### Matching Logic
```
Source Type Names    Destination Type Names    Action (without --force)
────────────────────────────────────────────────────────────────────────
User                 User                      UPDATE if icons differ
User                 user                      SKIP or UPDATE if --ignore-case
Hardware             (not in dest)             MISSING_DST
Old Type             (removed)                 (no entry)
Service (no icon)    Service                   SKIP_NO_SRC_ICON
```

---

## 5. backup_restore_assets_data.py

### What It Does

Backs up every **object** in an Assets schema and restores it into the same schema, a
different schema, or a schema on a different site. The other scripts in this toolkit deal
with the schema *definition*; this one deals with the data inside it, and can rebuild the
definition too.

A backup is keyed by object type **name** and attribute **name**, never by the numeric ids
of the workspace it came from, which is what makes the file portable between sites.

### How It Does It

**Backup**

1. Discovers the workspace, loads the schema, its object types and every attribute definition.
2. Pages each object type with `POST /object/aql` (`objectTypeId = N`).
3. Serialises each object keyed by attribute name, resolving the workspace-specific parts
   into portable form: object references become the target's `objectKey` + label + type,
   statuses become their name, users become an account id plus email, icons become icon names.
4. Writes one JSON document, or JSONL streamed to disk for large schemas.

The AQL endpoint caps how many results a single query returns (historically 1000). When a
scan reports it was capped, the backup re-runs it with `order by objectId` and continues by
keyset, so a type with 50,000 objects still exports in full. Each type is also cross-checked
against its reported `objectCount`; a short export exits non-zero rather than reporting
success.

**Restore**

1. Maps the backup's object types and attributes onto the target **by name** (`--map-file`
   handles renames, `--ignore-case` relaxes matching), and prints the full mapping before
   writing anything.
2. With `--create-missing-types`, builds the structure first: object types parents-first so
   inheritance survives and icons matched by name, then attributes -- object references
   pointed at the newly created types, status values remapped by name, cardinality, options,
   suffix, regex and the label flag carried over. Assets creates `Key`, `Created`, `Updated`
   and the `Name` label attribute itself, so those are never duplicated.
3. **Pass 1** writes the objects. Object types are visited in dependency order, so a
   mandatory reference usually resolves on the first write instead of failing validation.
4. **Pass 2** links the references that could not be resolved yet -- forward references,
   reference cycles, same-type references.

Existing objects are matched with `--match-by`, which is what makes a restore idempotent:

| `--match-by` | Use when |
|---|---|
| `key` | Restoring into the schema the backup came from, **or** into a fresh/empty schema where nothing can collide. Exact 1:1. |
| `label` | Refreshing an existing schema where labels are unique. |
| `attribute:<Name>` | You have a real business key such as a serial number. |

Before writing anything, the restore checks whether any backed-up objects share a
`--match-by` value. Two records with the same match value resolve to the same target object,
so the second would overwrite the first and never exist in the target -- silent data loss.
That is knowable from the backup alone, so the run prints the offending values and **stops
with exit 2 having written nothing**. Pick `--match-by key` (object keys are unique, correct
for a fresh or same-schema restore), `--match-by attribute:<Name>` if you have a business
key, or pass `--allow-match-collisions` to accept the loss deliberately.

Anything that cannot be restored -- an unresolved reference, a failed object type -- is
reported and forces a non-zero exit, so an incomplete restore cannot be mistaken for a clean
one.

### How to Run It

**Back up a schema**

```bash
python backup_restore_assets_data.py backup \
  --site "yourcompany.atlassian.net" \
  --schema-id 27 \
  --email "you@company.com" \
  --pat-token "YOUR_PAT_TOKEN" \
  --out ./backups/schema27.jsonl
```

**Restore into an empty schema** (create the schema in the Assets UI first, then):

```bash
python backup_restore_assets_data.py restore \
  --schema-id 42 \
  --in ./backups/schema27.jsonl \
  --create-missing-types \
  --match-by key \
  --dry-run
```

Drop `--dry-run` to execute. `--dry-run` simulates the structure it would create, so the
preview reports the real object and attribute counts rather than zeros.

**Restore onto a different site**

```bash
python backup_restore_assets_data.py restore \
  --env-file .env.target \
  --schema-id 42 \
  --in ./backups/schema27.jsonl \
  --create-missing-types --match-by key
```

**Key options**

| Option | Effect |
|---|---|
| `--create-missing-types` | Build object types and attributes the target lacks |
| `--match-by key\|label\|attribute:<Name>` | How existing objects are matched (default `label`) |
| `--on-existing update\|skip\|create` | What to do on a match (default `update`) |
| `--map-file FILE` | Rename map for schemas whose names drifted |
| `--no-clear` | On update, leave target attributes absent from the backup untouched |
| `--resolve-users-by-email` | Re-resolve user attributes against the target site |
| `--delete-extra` (+ `--yes`) | Delete target objects not in the backup (exact mirror) |
| `--allow-match-collisions` | Proceed even when backed-up objects share a `--match-by` value |
| `--allow-unresolved-references` | Exit 0 even when some references could not be resolved |
| `--report FILE` | JSON report: mapping, counts, failures, every unresolved reference |
| `--aql "..."` | Extra AQL predicate ANDed onto each backup query |

**Exit codes**: `0` clean, `2` something was not restored, `1` fatal error (bad credentials).

### What It Does Not Cover

- **Object attachments.** The Assets Cloud REST API exposes no public endpoints for them
  ([JSDCLOUD-10454](https://jira.atlassian.com/browse/JSDCLOUD-10454)).
- **The object schema itself.** Create the empty schema first; `--create-missing-types`
  fills in object types and attributes, not the schema container.
- **Project / Version / Confluence attributes** are captured, but their ids belong to the
  source site and are flagged with a warning when restored elsewhere.

---

## Common Parameters Across Scripts

### Authentication
- **Email**: Atlassian account email address
- **PAT Token**: Generate at https://id.atlassian.com/manage-profile/security/api-tokens (Personal Access Token)
  - Use a **classic (unscoped)** token. Scoped tokens also start with `ATATT` but are
    rejected by the site-level REST endpoints these scripts call.
  - The email must be the account that created the token, or auth fails with a 401 that
    looks identical to a bad token.

#### Using a .env file

All scripts read credentials from a gitignored `.env` file, so they do not have to be
repeated on every command:

```bash
cp .env.example .env
chmod 600 .env
```

```ini
ATLASSIAN_SITE=yourcompany.atlassian.net
ATLASSIAN_EMAIL=you@company.com
ATLASSIAN_PAT_TOKEN=ATATT3x...        # ATLASSIAN_API_TOKEN / ATLASSIAN_TOKEN also accepted
```

`sync_icons_schema.py` additionally reads `ATLASSIAN_DST_SITE`, `ATLASSIAN_DST_EMAIL` and
`ATLASSIAN_DST_API_TOKEN`, each falling back to the source variable when unset.

Precedence, highest first: command-line flags, then real environment variables (an `export`,
or a secrets manager injecting the value), then the `.env` file, then an interactive prompt
for whatever is still missing. Because the file never overwrites a variable that is already
set, you can keep a `.env` for everyday use and still override one value for a single run.

Lookup order: `--env-file <path>` if given (a missing path is an error, not a silent
fallback), then `./.env`, then a `.env` next to the script and in its parent directories.
The loader warns if the file is readable by other users, and never logs the values.

### Logging
- `--log-level {DEBUG, INFO, WARN, ERROR}`: Controls verbosity (default: INFO)
  - **DEBUG**: Detailed operation logs, HTTP traces, full payloads
  - **INFO**: High-level progress, key milestones
  - **WARN**: Warnings and non-critical issues
  - **ERROR**: Errors only

### Common Patterns
- **Dry-Run**: Shows what would happen without making changes (`--dry-run`)
- **Parallel Execution**: Controls concurrency (`--max-workers N`)
- **Error Handling**: Continue despite errors (`--continue-on-error`) or fail fast (`--fail-fast`)
- **Interactive Prompts**: Missing credentials prompted interactively if not provided

---

## Error Handling & Troubleshooting

### Authentication Failures
```
Error: Auth/permission error: 401 Unauthorized
→ Check email, API token, and that it hasn't expired
→ Verify account has necessary permissions in Jira
```

### Rate Limiting
```
Error: 429 Too Many Requests
→ Script automatically backs off and retries
→ Reduce --max-workers if frequently rate-limited
```

### Schema Not Found
```
Error: No object types found; nothing to export.
→ Verify schema-id exists and you have access
→ Check with --dry-run first
```

### Permission Errors
```
Error: Blocked by constraint: Cannot delete, object in use
→ May need to delete child objects first (scripts handle this automatically)
→ Check for object dependencies
```

### Network Timeouts
- Default timeout: 30 seconds
- Scripts implement exponential backoff for transient errors
- Check network connectivity and Atlassian API status

---

## API Endpoints Reference

| Script | Service | Endpoint | Purpose |
|--------|---------|----------|---------|
| All | Atlassian Cloud | `https://{site}/rest/servicedeskapi/assets/workspace` | Get workspace ID |
| Export | Assets API | `https://api.atlassian.com/jsm/assets/workspace/{ws}/v1/objectschema/{id}/objecttypes/flat` | List object types |
| Export | Assets API | `https://api.atlassian.com/jsm/assets/workspace/{ws}/v1/objecttype/{id}/attributes` | Get attributes |
| Export | Assets API | `https://api.atlassian.com/jsm/assets/workspace/{ws}/v1/icon/{id}/icon.png` | Download icons |
| Delete | Assets API | `https://api.atlassian.com/jsm/assets/workspace/{ws}/v1/objecttype/{id}` | Delete object type |
| Sync | Assets API | `https://api.atlassian.com/jsm/assets/workspace/{ws}/v1/objecttype/{id}` | Update (PUT) icon |

---

## Performance Tips

1. **Parallel Operations**: Increase `--max-workers` for faster bulk operations (16-32 typical)
2. **Batch Deletions**: Delete multiple schemas in sequence to avoid hitting rate limits
3. **Icon Syncing**: Match hundreds of types efficiently with parallel workers
4. **Credential Caching**: Store credentials in environment variables to skip prompts
5. **Dry-Run First**: Always use `--dry-run` before destructive operations

---

## Security Notes

- **Never commit API tokens** to version control
- **Use environment variables** for credentials in CI/CD:
  ```bash
  export ATLASSIAN_EMAIL="your@email.com"
  export ATLASSIAN_TOKEN="secret_token"
  ```
- **Restrict file permissions** on output files containing schema data
- **Audit deletions** - keep dry-run logs showing what was deleted
- **Use service accounts** for automation, not personal accounts
