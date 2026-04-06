# JSM Assets Management Scripts

A collection of Python scripts for managing Atlassian JSM (Jira Service Management) Assets in Cloud environments. These scripts provide utilities for syncing icons between schemas, exporting schema data with icons, and bulk deleting object types.

## Scripts Overview

### 1. sync_icons_schema.py
Synchronizes object type icons between two JSM Assets Cloud schemas by matching object type names. Useful for maintaining consistent iconography across different environments or schemas.

### 2. export_assets_schema_with_icons.py  
Exports a complete Assets schema definition including object types, attributes, and downloads associated icons. Creates a comprehensive backup that can be used for documentation or migration purposes.

### 3. fast_delete_assets_object_types.py
Performs bulk deletion of all object types in a schema using parallel processing and dependency-aware deletion waves. Designed for fast cleanup of test schemas or complete schema resets.

### 4. guid_replacer.py
Converts schema files from GUID-based external IDs to human-readable names. Transforms complex GUID references into clean, meaningful identifiers following consistent naming conventions. Particularly useful for schemas exported from identity management systems.

## Prerequisites

- Python 3.7+
- Valid Atlassian API token
- Access to JSM Assets in Atlassian Cloud

## Installation

### Quick Setup

1. Clone or download the scripts to your local machine
2. Create and activate a virtual environment (recommended)
3. Install required dependencies

### Detailed Steps

#### On macOS/Linux:
```bash
# Navigate to the scripts directory
cd /path/to/assets-scripts

# Create virtual environment
python3 -m venv venv

# Activate virtual environment
source venv/bin/activate

# Install dependencies
pip install -r requirements.txt
```

#### On Windows:
```cmd
# Navigate to the scripts directory
cd C:\path\to\assets-scripts

# Create virtual environment
python -m venv venv

# Activate virtual environment
venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt
```

#### Alternative using conda:
```bash
# Create conda environment
conda create -n assets-scripts python=3.9

# Activate environment
conda activate assets-scripts

# Install dependencies
pip install -r requirements.txt
```

### Verify Installation
```bash
# Check that packages are installed
pip list

# Test script help
python sync_icons_schema.py --help
```

The required packages are:
- `httpx` - Modern HTTP client for API requests
- `rich` - Enhanced terminal output and tables
- `anyio` - Async/await support and concurrency

## Authentication

All scripts require Atlassian API authentication:
- **Site**: Your Atlassian site (e.g., `yourcompany.atlassian.net`)
- **Email**: Your Atlassian account email
- **API Token**: Generate at https://id.atlassian.com/manage-profile/security/api-tokens
- **Schema ID**: Found in the Assets schema URL or via API

## Script Details

### sync_icons_schema.py

**Purpose**: Copy object type icons from a source schema to a destination schema by matching object type names.

**Key Features**:
- Matches object types by name (with optional case-insensitive matching)
- Shows detailed execution plan before making changes
- Concurrent updates with configurable worker limits
- Comprehensive error handling and retry logic
- Detailed logging with multiple verbosity levels

**Usage**:
```bash
# Interactive mode (will prompt for missing parameters)
python sync_icons_schema.py

# Command line mode with all parameters
python sync_icons_schema.py \
  --src-site "source.atlassian.net" \
  --src-schema-id 123 \
  --src-email "user@company.com" \
  --src-token "SOURCE_API_TOKEN" \
  --dst-site "destination.atlassian.net" \
  --dst-schema-id 456 \
  --dst-email "user@company.com" \
  --dst-token "DEST_API_TOKEN" \
  --max-workers 12 \
  --dry-run
```

**Options**:
- `--ignore-case`: Match object type names case-insensitively
- `--force`: Update icons even when source and destination have the same icon ID
- `--max-workers N`: Number of parallel updates (default: 12)
- `--dry-run`: Show plan without making changes
- `--continue-on-error`: Continue processing despite errors (default: true)
- `--fail-fast`: Stop on first error
- `--log-level`: DEBUG, INFO, WARN, ERROR (default: INFO)
- `--trace-http`: Enable detailed HTTP request/response logging

### export_assets_schema_with_icons.py

**Purpose**: Export complete schema definition with object types, attributes, and icon files.

**Key Features**:
- Downloads object type icons in multiple sizes (16px and 48px)
- Exports complete object type definitions including attributes
- Creates structured JSON output with metadata
- Organizes downloaded icons in separate directory
- Handles missing icons gracefully

**Usage**:
```bash
python export_assets_schema_with_icons.py \
  --site "yourcompany.atlassian.net" \
  --schema-id 27 \
  --email "you@company.com" \
  --api-token "YOUR_API_TOKEN" \
  --out-dir "./assets-schema-export" \
  --dry-run
```

**Output Structure**:
```
assets-schema-export/
├── schema_with_icons.json    # Complete schema definition
└── icons/                    # Downloaded icon files
    ├── TypeName__123_16.png  # 16px icons
    └── TypeName__123_48.png  # 48px icons
```

**Options**:
- `--out-dir`: Output directory (default: `./assets-schema-export`)
- `--dry-run`: Show what would be exported without downloading

### fast_delete_assets_object_types.py

**Purpose**: Bulk delete all object types in a schema using dependency-aware deletion waves.

**Key Features**:
- Analyzes object type hierarchy and creates deletion waves
- Deletes in correct order (children before parents)
- Parallel processing within each wave for speed
- Comprehensive error handling and retry logic
- Shows detailed deletion plan before execution

**Usage**:
```bash
# Interactive mode
python fast_delete_assets_object_types.py

# Command line mode
python fast_delete_assets_object_types.py \
  --site "yourcompany.atlassian.net" \
  --schema-id 27 \
  --email "you@company.com" \
  --api-token "YOUR_API_TOKEN" \
  --max-workers 16 \
  --dry-run
```

**Options**:
- `--max-workers N`: Parallel deletions per wave (default: 16)
- `--dry-run`: Show deletion plan without executing
- `--continue-on-error`: Continue despite errors (default: true)
- `--fail-fast`: Stop on first error

### guid_replacer.py

**Purpose**: Convert schema files from GUID-based external IDs to human-readable names.

**Key Features**:
- Automatically detects and maps all GUID references in schema files
- Uses intelligent naming conventions (e.g., `cmdb_users`, `users_display_name`)
- Preserves original files and creates cleaned versions
- Shows detailed mapping summary before applying changes
- Handles object types, attributes, and reference relationships
- Generates unique names to avoid conflicts

**Usage**:
```bash
python guid_replacer.py schema_file.json
```

**Naming Convention**:
- **Object Types**: `cmdb-{object_name}` (e.g., `cmdb-users`, `cmdb-groups`)
- **Attributes**: `{object_name}-{attribute_name}` (e.g., `users-email`, `groups-description`)
- **References**: Uses the target object type name for consistency

**Example**:
```bash
# Convert schema with GUIDs to readable names
python guid_replacer.py schema_export.json

# Output will be: schema_export_cleaned.json
```

**Sample Files**: See `examples/` directory for before/after examples:
- `examples/entra_id_schema.json` - Original schema with GUIDs (real-world example)
- `examples/entra_id_schema_cleaned.json` - Cleaned schema with readable names

## Common Parameters

All scripts support:
- `--site`: Atlassian site URL (without https://)
- `--email`: Your Atlassian account email
- `--api-token`: Your Atlassian API token
- `--schema-id`: Assets schema ID to operate on
- `--dry-run`: Preview mode without making changes

## Safety Features

- **Dry Run Mode**: All scripts support `--dry-run` to preview changes
- **Interactive Prompts**: Scripts will prompt for missing credentials
- **Detailed Logging**: Comprehensive logging with configurable verbosity
- **Error Handling**: Robust retry logic and error recovery
- **Progress Reporting**: Real-time status updates and summary reports

## Security Best Practices

- Never commit API tokens to version control
- Use environment variables for credentials:
  ```bash
  export ATLASSIAN_EMAIL="your@email.com"
  export ATLASSIAN_TOKEN="your_api_token"
  ```
- Run with `--dry-run` first to verify operations
- Test on non-production schemas first

## Error Handling

All scripts include:
- Automatic retry with exponential backoff
- Rate limiting respect (HTTP 429 responses)
- Authentication error detection
- Network timeout handling
- Detailed error messages and suggested fixes

## Performance Notes

- **sync_icons_schema.py**: Concurrent updates with configurable parallelism
- **export_assets_schema_with_icons.py**: Sequential processing to avoid rate limits
- **fast_delete_assets_object_types.py**: Wave-based parallel deletion for maximum speed
- **guid_replacer.py**: Local file processing with intelligent GUID detection and mapping

## Troubleshooting

### Common Issues

1. **Authentication Errors (401/403)**:
   - Verify email and API token are correct
   - Ensure API token has appropriate permissions
   - Check if account has access to the specified site

2. **Schema Not Found (404)**:
   - Verify schema ID is correct
   - Ensure schema exists and is accessible

3. **Rate Limiting (429)**:
   - Scripts automatically handle rate limits
   - Reduce `--max-workers` if encountering frequent rate limits

4. **Network Timeouts**:
   - Check internet connectivity
   - Try again as Atlassian APIs may have temporary issues

### Debug Mode

Enable debug logging for detailed troubleshooting:
```bash
python script_name.py --log-level DEBUG --trace-http
```

This provides:
- Detailed HTTP request/response logging
- API call timing information
- Full error stack traces

## API Rate Limits

Atlassian Cloud APIs have rate limits:
- Respect `Retry-After` headers (automatically handled)
- Use reasonable concurrency levels
- Monitor for 429 responses

## Examples

> 📁 **Sample Files**: See the `examples/` directory for complete before/after schema files demonstrating GUID replacement functionality.

### Complete Icon Sync Workflow
```bash
# 1. Export source schema for backup
python export_assets_schema_with_icons.py \
  --site "source.atlassian.net" \
  --schema-id 123 \
  --email "user@company.com" \
  --api-token "TOKEN" \
  --out-dir "./backup-source"

# 2. Preview icon sync
python sync_icons_schema.py \
  --src-site "source.atlassian.net" \
  --src-schema-id 123 \
  --dst-site "destination.atlassian.net" \
  --dst-schema-id 456 \
  --dry-run

# 3. Execute icon sync
python sync_icons_schema.py \
  --src-site "source.atlassian.net" \
  --src-schema-id 123 \
  --dst-site "destination.atlassian.net" \
  --dst-schema-id 456
```

### Schema Reset Workflow
```bash
# 1. Export current schema
python export_assets_schema_with_icons.py \
  --site "yourcompany.atlassian.net" \
  --schema-id 27 \
  --out-dir "./backup-before-reset"

# 2. Preview deletion
python fast_delete_assets_object_types.py \
  --site "yourcompany.atlassian.net" \
  --schema-id 27 \
  --dry-run

# 3. Execute deletion
python fast_delete_assets_object_types.py \
  --site "yourcompany.atlassian.net" \
  --schema-id 27
```

### Schema GUID Cleanup Workflow
```bash
# 1. Convert exported schema to readable format
python guid_replacer.py schema_export.json
# Creates: schema_export_cleaned.json

# 2. Review the mappings and cleaned file
# Original: "externalId": "cmdb::externalId/15074938-6f41-458e-a33a-85050e51768a"
# Cleaned:  "externalId": "cmdb-users"

# 3. Use cleaned schema for documentation or re-import
```

### GUID Replacement Example

**Before** (`examples/entra_id_schema.json`):
```json
{
  "name": "Users",
  "externalId": "cmdb::externalId/15074938-6f41-458e-a33a-85050e51768a",
  "attributes": [
    {
      "name": "Name",
      "externalId": "cmdb::externalId/40f847d2-afcc-4a4d-ad7c-6b27af5ff03e"
    },
    {
      "name": "Groups",
      "referenceObjectTypeExternalId": "cmdb::externalId/41e91a14-2f0f-4c9b-8716-b739a1307978"
    }
  ]
}
```

**After** (`examples/entra_id_schema_cleaned.json`):
```json
{
  "name": "Users", 
  "externalId": "cmdb-users",
  "attributes": [
    {
      "name": "Name",
      "externalId": "users-name"
    },
    {
      "name": "Groups",
      "referenceObjectTypeExternalId": "cmdb-groups"
    }
  ]
}
```

## Contributing

### Development Workflow

When contributing changes to these scripts:

1. **Create a feature branch** from main:
   ```bash
   git checkout -b feature/your-feature-name
   ```

2. **Make your changes** following these guidelines:
   - Test with `--dry-run` first
   - Add appropriate error handling
   - Update this README for new features
   - Follow existing code style and patterns

3. **Test thoroughly**:
   ```bash
   # Test all scripts with dry-run
   python sync_icons_schema.py --dry-run
   python export_assets_schema_with_icons.py --dry-run
   python fast_delete_assets_object_types.py --dry-run
   ```

4. **Submit a Pull Request**:
   - Push your feature branch to the repository
   - Create a pull request against the `main` branch
   - Include a clear description of changes and why they're needed
   - Reference any related issues

### Pull Request Guidelines

- **Never push directly to main** - always use pull requests
- Include test results and screenshots if applicable
- Update documentation for any new features or changed behavior
- Ensure all scripts still work with existing command-line interfaces
- Add examples to the README if introducing new functionality

### Code Review Process

All changes should be reviewed before merging:
- Test the changes in a development environment
- Verify backward compatibility
- Check that error handling is appropriate
- Ensure security best practices are followed

## License

These scripts are provided as-is for managing JSM Assets. Use at your own risk and always test in non-production environments first.

## Support

For issues with:
- **Atlassian APIs**: Check [Atlassian Developer Documentation](https://developer.atlassian.com/)
- **JSM Assets**: Refer to [Assets Cloud REST API](https://developer.atlassian.com/cloud/assets/rest/)
- **Script Issues**: Review error messages and try debug mode first

---

**⚠️ Warning**: These scripts can make significant changes to your Assets schemas. Always use `--dry-run` first and test in non-production environments.