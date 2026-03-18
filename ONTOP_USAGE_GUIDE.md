# Ontop/SPARQL Integration Guide

## Overview

The refactored `OCELSchemaInferrer` class now uses **Ontop** and **SPARQL** for O2O schema inference instead of direct SQL queries against DuckDB. This provides a Virtual Knowledge Graph (VKG) layer that separates data from ontologies and enables semantic reasoning.

## Key Features

### 1. Dynamic OBDA Mapping Generation
The class automatically generates Object-Based Data Access (OBDA) mappings that map relational tables to RDF/linked data:

```python
inferrer = OCELSchemaInferrer(
    'data/ocel.json',
    ontop_sparql_endpoint='http://ontop:8080/sparql'
)
```

### 2. Custom Mapping Templates
You can customize the mapping template before running inference:

```python
# Get the default template
template = inferrer.get_default_mapping_template()

# Modify it
template['mappings']['events']['target'] = '''
    ex:{eid} a ocel:Event ;
        ocel:hasActivity {activity} ;
        ocel:timestamp {timestamp} ;
        ocel:customProp {custom_value} .
'''

# Set the custom template
inferrer.set_custom_mapping_template(template)

# Run inference with the custom mappings
schema_df = inferrer.run_inference()
```

### 3. Direct SPARQL Queries
Execute SPARQL queries directly against the virtual knowledge graph:

```python
# After run_inference(), execute custom SPARQL
results = inferrer.query_sparql('''
    PREFIX ex: <http://www.example.com/>
    PREFIX ocel: <https://stl.mie.utoronto.ca/ontologies/ocel/>
    
    SELECT ?otype1 ?otype2 (COUNT(*) as ?connections)
    WHERE {
        ?obj1 a ocel:Object ; ocel:hasType ?otype1 .
        ?obj2 a ocel:Object ; ocel:hasType ?otype2 .
        ?obj1 ocel:relatedVia ?event ?obj2 .
    }
    GROUP BY ?otype1 ?otype2
    LIMIT 100
''')

print(results)  # Returns a pandas DataFrame
```

### 4. Test Ontop Connection
Before running full inference, test the connection:

```python
if inferrer.test_sparql_connection():
    schema_df = inferrer.run_inference()
else:
    print("Ontop service not available")
```

## Architecture

```
OCEL JSON
    ↓
[_load_and_transform()]  →  Parquet files
    ↓
[_init_db_tables()]  →  DuckDB (relational data)
    ↓
[_generate_obda_mappings()]  →  OBDA mapping file
    ↓
Ontop Virtual Knowledge Graph
    ↓
[_calculate_cardinalities_sparql()]  →  SPARQL queries
    ↓
O2O Schema (DataFrame)
```

## Mapping Template Structure

The mapping template is a dictionary with this structure:

```python
{
    "prefixes": {
        "ex": "http://www.example.com/",
        "ocel": "https://stl.mie.utoronto.ca/ontologies/ocel/",
        "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
        "xsd": "http://www.w3.org/2001/XMLSchema#"
    },
    "mappings": {
        "mapping_id": {
            "target": "ex:{column1} a ocel:Class ; ocel:prop1 {column2} .",
            "source": "SELECT column1, column2, ... FROM table_name"
        },
        ...
    }
}
```

### Default Mappings

The default template includes mappings for:
- **events**: Event instances with activity and timestamp
- **e2o**: Event-to-Object relationships
- **objects**: Object instances with type and ID
- **o2o**: Object-to-Object relationships via events

## Configuration Parameters

```python
OCELSchemaInferrer(
    ocel_json_path: str,                    # Path to OCEL JSON file
    output_dir: str = None,                 # Output directory (default: same as input)
    ontop_sparql_endpoint: str = "http://ontop:8080/sparql",  # Ontop endpoint
    ontop_mapping_dir: str = "/opt/ontop/input",              # Mapping file location
    use_parquet_backend: bool = True        # Use Parquet files as data backend
)
```

## Docker Setup

The Ontop service must be running via docker-compose:

```bash
docker-compose -f .devcontainer/docker-compose.yml up -d ontop
```

The service will be available at `http://ontop:8080/sparql` from within the Python container.

## Example Workflow

```python
# Initialize
inferrer = OCELSchemaInferrer(
    'input/data/bpi17_ocel.json',
    output_dir='input/data/bpi17/',
    ontop_sparql_endpoint='http://ontop:8080/sparql'
)

# Test connection
inferrer.test_sparql_connection()

# Run inference (generates mappings and executes SPARQL)
schema_df = inferrer.run_inference()

# View results
print(schema_df)

# Execute custom SPARQL query
custom_results = inferrer.query_sparql('''
    PREFIX ex: <http://www.example.com/>
    SELECT ?otype1 ?otype2 ?viatype WHERE {
        ?obj1 a ex:Object ; ex:hasType ?otype1 .
        ?obj1 ex:relatedVia ?event ?obj2 .
        ?event a ex:Event ; ex:hasActivity ?viatype .
        ?obj2 a ex:Object ; ex:hasType ?otype2 .
    }
    LIMIT 50
''')

# Visualize schema
inferrer.visualize_schema(schema_df, 'output/graph.html')
```

## Benefits of SPARQL/Ontop Approach

1. **Semantic Flexibility**: Map to arbitrary ontologies, not just database schema
2. **Data Independence**: Separate representation layer from data layer
3. **Reusability**: Same Ontop instance can handle multiple datasets
4. **Extensibility**: Add reasoning rules and derived predicates via SPARQL
5. **Standards-Based**: SPARQL and RDF are W3C standards

## Troubleshooting

### Connection Error
If you get "Failed to connect to SPARQL endpoint":
- Verify Ontop service is running: `docker ps | grep ontop`
- Check the endpoint URL: default is `http://ontop:8080/sparql`
- Ensure the Python container can reach the Ontop service

### No Results from SPARQL
- Check the OBDA mappings were generated: `ls output/*_mapping.obda`
- Verify prefixes in your SPARQL query match the mapping template
- Use `inferrer.test_sparql_connection()` to verify basic connectivity

### Mapping Issues
- Review generated OBDA file in output directory
- Check DuckDB tables exist: `duckdb input/data/bpi17/bpi17.duckdb` then `SELECT * FROM log_events LIMIT 1;`
- Ensure table names in mappings match DuckDB schema
