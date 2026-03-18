"""
OCEL Object Role Ontology Inference Module

This module provides the OCELSchemaInferrer class for inferring Object Interaction Graphs (OIG)
and cardinalities from OCEL 2.0 JSON logs using Ontop and SPARQL queries
for virtual knowledge graph reasoning.

Features:
- Loads OCEL 2.0 JSON logs and transforms them into intermediate tables
- Generates dynamic ORO construction mappings for mapping relational data to RDF
- Executes SPARQL queries through the Ontop SPARQL endpoint
- Infers O2O relationships and cardinalities
- Supports customizable mapping templates

Usage:
    # Basic usage
    inferrer = OCELSchemaInferrer(
        'path/to/ocel.json',
        ontop_sparql_endpoint='http://ontop:8080/sparql'
    )
    oig_df = inferrer.run_inference()
    
    # Custom mapping template
    custom_template = inferrer.get_default_mapping_template()
    # Modify template as needed
    inferrer.set_custom_mapping_template(custom_template)
    oig_df = inferrer.run_inference()
    
    # Execute custom SPARQL queries
    results = inferrer.query_sparql('''
        SELECT ?obj1 ?obj2 WHERE {
            ?obj1 ocel:relatedVia ?event ?obj2 .
        }
        LIMIT 10
    ''')

Dependencies:
    - pm4py: OCEL data loading
    - duckdb: Relational data storage
    - SPARQLWrapper: SPARQL endpoint communication
    - Ontop: Virtual knowledge graph layer (running as a separate service through docker-compose)
"""

import os
import re
import time
import pandas as pd
import duckdb
import pm4py
from pathlib import Path
from pyvis.network import Network 
import json
import requests
from dataclasses import dataclass
from typing import Dict, Optional, List
from SPARQLWrapper import SPARQLWrapper, JSON as SPARQL_JSON


@dataclass(frozen=True)
class OntologicalRoleCategory:
    """Definition of an ontological role category inferred from VKG queries."""

    name: str
    infer_query: str
    counterexample_query_template: str
    description: str = ""


class OCELSchemaVisualizer:
    """A class to support all graph visualization rendering and HTML injection logic 
    based on the object interaction graphs and aggregations generated in the OCELSchemaInferrer class."""

    def __init__(self, template_dir: str = "graph_viz", log_fn=None):
        self.template_dir = Path(template_dir)
        self._log_fn = log_fn

    def _log(self, message: str) -> None:
        if self._log_fn:
            self._log_fn(message)

    def visualize_object_interaction_graph(self, schema_df: pd.DataFrame, output_file: str = "object_interaction_graph.html"):
        """
        Visualizes the Object Interaction Graph (OIG) using PyVis (interactive HTML).
        Nodes are Object Types (sized by max population).
        Edges are Event Types (labeled with cardinalities).
        """
        self._log(f"Generating interactive Object Interaction Graph (OIG) visualization: {output_file}")

        net = Network(height="100vh", width="100%", bgcolor="#f0f2f5", font_color="#333", directed=False)

        node_pops = {}
        for _, row in schema_df.iterrows():
            src = row['otype1']
            tgt = row['otype2']
            node_pops[src] = row['otype1_total_pop']
            node_pops[tgt] = row['otype2_total_pop']

        for node, pop in node_pops.items():
            label = f"{node}\n(Total={pop})"
            net.add_node(
                node,
                label=label,
                title=f"Object: {node} (Total Pop: {pop})",
                shape='box',
                font={'size': 20, 'face': 'Arial', 'color': '#333'},
                color={'background': '#ffffff', 'border': '#1a73e8', 'highlight': {'background': '#e8f0fe', 'border': '#1a73e8'}},
                borderWidth=2,
                margin=15,
                shadow=True
            )

        for idx, row in schema_df.iterrows():
            src = row['otype1']
            tgt = row['otype2']
            event = row['viatype']
            card_ab = f"{int(row['ABCardinalityMin'])}..{int(row['ABCardinalityMax'])}"
            card_ba = f"{int(row['BACardinalityMin'])}..{int(row['BACardinalityMax'])}"
            edge_label = f"{event}\n{card_ab} : {card_ba}"

            net.add_edge(
                src,
                tgt,
                id=str(idx),
                label=edge_label,
                color={'color': '#5f6368', 'highlight': '#d93025'},
                font={'align': 'horizontal', 'size': 14, 'background': '#fafafa', 'strokeWidth': 1, 'strokeColor': '#cccccc'},
                width=1.5,
                arrowStrikethrough=False
            )

        net.set_options("""
        var options = {
          "physics": {
            "barnesHut": {
              "gravitationalConstant": -20000,
              "centralGravity": 0.1,
              "springLength": 350,
              "springConstant": 0.03,
              "damping": 0.5,
              "avoidOverlap": 0.6
            },
            "minVelocity": 0.75,
            "stabilization": {
                "enabled": true,
                "iterations": 1000,
                "updateInterval": 50,
                "onlyDynamicEdges": false,
                "fit": true
            }
          },
          "edges": {
            "smooth": {
              "type": "dynamic",
              "forceDirection": "none",
              "roundness": 0.5
            },
            "arrows": {
              "to": {
                "enabled": true,
                "scaleFactor": 0.5
              }
            }
          }
        }
        """)

        net.write_html(output_file)
        self._inject_interactive_js(output_file, schema_df)
        self._log(f"Object Interaction Graph (OIG) saved to {output_file}")

    def visualize_schema(self, schema_df: pd.DataFrame, output_file: str = "schema_graph.html"):
        """Backward-compatible alias for visualize_object_interaction_graph()."""
        self.visualize_object_interaction_graph(schema_df, output_file)

    def visualize_object_role_ontology_graph(self, stats_df: pd.DataFrame, output_file: str = "object_role_ontology_graph.html"):
        """
        Visualizes object role ontology (ORO) triples in a tripartite graph:
        Event Type <-> EventObjectRole <-> Object Type.
        """
        self._log(f"Generating Object Role Ontology (ORO) graph visualization: {output_file}")

        if stats_df.empty:
            self._log("No Object Role Ontology (ORO) statistics available; skipping visualization.")
            return

        stats_df = (
            stats_df
            .groupby(['activity', 'otype'], as_index=False)
            .agg({
                'part_pop': 'max',
                'total_pop': 'max',
                'earliest_pop': 'max',
                'latest_pop': 'max',
                'object_role_min_card': 'min',
                'object_role_max_card': 'max',
                'event_role_min_card': 'min',
                'event_role_max_card': 'max',
                'min_card': 'min',
                'max_card': 'max'
            })
        )

        net = Network(height="100vh", width="100%", bgcolor="#f0f2f5", font_color="#333", directed=False)

        event_types = sorted(stats_df['activity'].unique().tolist())
        object_types = sorted(stats_df['otype'].unique().tolist())
        role_pairs = sorted(stats_df[['activity', 'otype']].drop_duplicates().itertuples(index=False, name=None))

        def format_role_display(activity: str, otype: str) -> str:
            activity_tokens = [t for t in re.split(r'[^A-Za-z0-9]+', str(activity).strip()) if t]
            object_tokens = [t for t in re.split(r'[^A-Za-z0-9]+', str(otype).strip()) if t]

            if len(activity_tokens) >= 2:
                activity_code = activity_tokens[0][0] + activity_tokens[1][0]
            elif len(activity_tokens) == 1:
                activity_code = activity_tokens[0][:2]
            else:
                activity_code = 'XX'

            activity_code = (activity_code + 'X')[:2].upper()
            object_code = (object_tokens[0][0] if object_tokens else 'X').upper()
            return f"Role_{activity_code}_{object_code}"

        def label_size_for_hex(label: str, font_size: int, padding: int, min_width: int, min_height: int):
            lines = [line for line in str(label).split('\n') if line is not None]
            if not lines:
                lines = ['']

            longest_line = max((len(line) for line in lines), default=0)
            line_count = max(len(lines), 1)

            approx_char_width = font_size * 0.72
            approx_line_height = font_size * 1.35

            width = int((longest_line * approx_char_width) + (padding * 2) + 24)
            height = int((line_count * approx_line_height) + (padding * 2) + 10)

            return {
                'minimum': max(width, min_width)
            }, {
                'minimum': max(height, min_height)
            }

        event_spacing = 150
        role_spacing = 150
        object_spacing = 150
        event_offset = -((len(event_types) - 1) * event_spacing) / 2 if event_types else 0
        role_offset = -((len(role_pairs) - 1) * role_spacing) / 2 if role_pairs else 0
        object_offset = -((len(object_types) - 1) * object_spacing) / 2 if object_types else 0

        for idx, event_type in enumerate(event_types):
            node_id = f"event::{event_type}"
            event_x = event_offset + (idx * event_spacing)
            net.add_node(
                node_id,
                label=f"Activity\n{event_type}",
                title=f"Activity: {event_type}",
                shape='ellipse',
                color={'background': '#fff4e5', 'border': '#f9ab00', 'highlight': {'background': '#fef7e0', 'border': '#f9ab00'}},
                borderWidth=2,
                font={'size': 18, 'face': 'Arial', 'color': '#333'},
                margin=14,
                shadow=True,
                group='event',
                x=event_x,
                y=170,
                physics=True
            )

        for idx, (activity, otype) in enumerate(role_pairs):
            role_x = role_offset + (idx * role_spacing)
            role_id = f"role::{activity}::{otype}"
            earliest_subrole_id = f"subrole::earliest::{activity}::{otype}"
            latest_subrole_id = f"subrole::latest::{activity}::{otype}"
            role_row = stats_df[(stats_df['activity'] == activity) & (stats_df['otype'] == otype)].iloc[0]
            part_pop = int(role_row['part_pop'])
            total_pop = int(role_row['total_pop'])
            earliest_pop = int(role_row['earliest_pop'])
            latest_pop = int(role_row['latest_pop'])
            min_card = int(role_row['min_card'])
            max_card = int(role_row['max_card'])
            object_role_min_card = int(role_row['object_role_min_card'])
            object_role_max_card = int(role_row['object_role_max_card'])
            event_role_min_card = int(role_row['event_role_min_card'])
            event_role_max_card = int(role_row['event_role_max_card'])
            role_display = format_role_display(activity, otype)
            earliest_label = f"Earliest\n{earliest_pop}/{part_pop}"
            latest_label = f"Latest\n{latest_pop}/{part_pop}"

            net.add_node(
                role_id,
                label=role_display,
                title=(
                    f"EventObjectRole<br>"
                    f"Role: {role_display}<br>"
                    f"Activity: {activity}<br>"
                    f"Object Type: {otype}<br>"
                    f"Participation: {part_pop}/{total_pop}<br>"
                    f"Earliest: {earliest_pop}/{part_pop}<br>"
                    f"Latest: {latest_pop}/{part_pop}<br>"
                    f"Events per Object: {object_role_min_card}..{object_role_max_card}<br>"
                    f"Objects per Event: {event_role_min_card}..{event_role_max_card}"
                ),
                shape='circle',
                color={'background': '#e6f4ea', 'border': '#188038', 'highlight': {'background': '#d7f1dd', 'border': '#188038'}},
                borderWidth=2,
                font={'size': 8, 'face': 'Arial', 'color': '#1f4f2b'},
                margin=2,
                shadow=True,
                group='role',
                x=role_x,
                y=0,
                physics=True
            )

            net.add_node(
                earliest_subrole_id,
                label=earliest_label,
                title=(
                    f"Earliest Subrole<br>"
                    f"Role: {role_display}<br>"
                    f"Earliest Participants: {earliest_pop}/{part_pop}"
                ),
                shape='circle',
                color={'background': '#e6f4ea', 'border': '#188038', 'highlight': {'background': '#d7f1dd', 'border': '#188038'}},
                borderWidth=2,
                font={'size': 7, 'face': 'Arial', 'color': '#0f5a24'},
                margin=2,
                shadow=False,
                group='subrole',
                x=role_x - 46,
                y=70,
                physics=True
            )

            net.add_node(
                latest_subrole_id,
                label=latest_label,
                title=(
                    f"Latest Subrole<br>"
                    f"Role: {role_display}<br>"
                    f"Latest Participants: {latest_pop}/{part_pop}"
                ),
                shape='circle',
                color={'background': '#fce8e6', 'border': '#c5221f', 'highlight': {'background': '#f9dedc', 'border': '#c5221f'}},
                borderWidth=2,
                font={'size': 7, 'face': 'Arial', 'color': '#8b1d1a'},
                margin=2,
                shadow=False,
                group='subrole',
                x=role_x + 46,
                y=70,
                physics=True
            )

        object_totals = (
            stats_df.groupby('otype', as_index=False)['total_pop']
            .max()
            .set_index('otype')['total_pop']
            .to_dict()
        )

        for idx, otype in enumerate(object_types):
            total_pop = int(object_totals.get(otype, 0))
            node_id = f"object::{otype}"
            object_x = object_offset + (idx * object_spacing)
            net.add_node(
                node_id,
                label=f"Object\n{otype}\n(Total={total_pop})",
                title=f"Object Type: {otype} (Total Pop: {total_pop})",
                shape='box',
                color={'background': '#ffffff', 'border': '#1a73e8', 'highlight': {'background': '#e8f0fe', 'border': '#1a73e8'}},
                borderWidth=2,
                font={'size': 16, 'face': 'Arial', 'color': '#333'},
                margin=14,
                shadow=True,
                group='object',
                x=object_x,
                y=-170,
                physics=True
            )

        for _, row in stats_df.iterrows():
            event_type = row['activity']
            otype = row['otype']
            part_pop = int(row['part_pop'])
            total_pop = int(row['total_pop'])
            earliest_pop = int(row['earliest_pop'])
            latest_pop = int(row['latest_pop'])
            min_card = int(row['min_card'])
            max_card = int(row['max_card'])
            object_role_min_card = int(row['object_role_min_card'])
            object_role_max_card = int(row['object_role_max_card'])
            event_role_min_card = int(row['event_role_min_card'])
            event_role_max_card = int(row['event_role_max_card'])
            role_id = f"role::{event_type}::{otype}"
            earliest_subrole_id = f"subrole::earliest::{event_type}::{otype}"
            latest_subrole_id = f"subrole::latest::{event_type}::{otype}"

            left_title = (
                f"playsRoleIn<br>"
                f"Activity: {event_type}<br>"
                f"Role: {event_type}/{otype}<br>"
                f"Objects per Event: {event_role_min_card}..{event_role_max_card}"
            )
            right_title = (
                f"isRoleOf<br>"
                f"Object Type: {otype}<br>"
                f"Participation: {part_pop}/{total_pop}<br>"
                f"Earliest: {earliest_pop}/{part_pop}<br>"
                f"Latest: {latest_pop}/{part_pop}<br>"
                f"Events per Object: {object_role_min_card}..{object_role_max_card}"
            )

            net.add_edge(
                f"event::{event_type}",
                role_id,
                id=f"edge::event_role::{event_type}::{otype}",
                label=f"{event_role_min_card}..{event_role_max_card}",
                title=left_title,
                color={'color': '#9aa0a6', 'highlight': '#5f6368'},
                font={'align': 'horizontal', 'size': 11, 'background': '#fafafa', 'strokeWidth': 1, 'strokeColor': '#dddddd'},
                width=1.5,
                length=110,
                hidden=True,
                arrowStrikethrough=False
            )

            net.add_edge(
                role_id,
                f"object::{otype}",
                id=f"edge::role_object::{event_type}::{otype}",
                label=f"{object_role_min_card}..{object_role_max_card}",
                title=right_title,
                color={'color': '#5f6368', 'highlight': '#d93025'},
                font={'align': 'horizontal', 'size': 12, 'background': '#fafafa', 'strokeWidth': 1, 'strokeColor': '#cccccc'},
                width=2,
                length=75,
                hidden=True,
                arrowStrikethrough=False
            )

            net.add_edge(
                role_id,
                earliest_subrole_id,
                id=f"edge::role_subrole::earliest::{event_type}::{otype}",
                label=f"{earliest_pop}/{part_pop}",
                title=f"Earliest participants for role {event_type}/{otype}: {earliest_pop}/{part_pop}",
                color={'color': '#34a853', 'highlight': '#188038'},
                font={'align': 'horizontal', 'size': 10, 'background': '#fafafa', 'strokeWidth': 1, 'strokeColor': '#dddddd'},
                width=1.3,
                length=28,
                hidden=True,
                arrowStrikethrough=False
            )

            net.add_edge(
                role_id,
                latest_subrole_id,
                id=f"edge::role_subrole::latest::{event_type}::{otype}",
                label=f"{latest_pop}/{part_pop}",
                title=f"Latest participants for role {event_type}/{otype}: {latest_pop}/{part_pop}",
                color={'color': '#ea4335', 'highlight': '#c5221f'},
                font={'align': 'horizontal', 'size': 10, 'background': '#fafafa', 'strokeWidth': 1, 'strokeColor': '#dddddd'},
                width=1.3,
                length=28,
                hidden=True,
                arrowStrikethrough=False
            )

        net.set_options('''
        var options = {
          "layout": {
                        "improvedLayout": true
          },
          "physics": {
                        "enabled": false,
                        "solver": "barnesHut",
                        "barnesHut": {
                            "gravitationalConstant": -5200,
                            "centralGravity": 0.26,
                            "springLength": 95,
                            "springConstant": 0.07,
                            "damping": 0.84,
                            "avoidOverlap": 0.65
                        },
                        "maxVelocity": 4,
                        "minVelocity": 0.45,
                        "stabilization": {
                            "enabled": true,
                            "iterations": 240,
                            "updateInterval": 25,
                            "fit": true
                        }
          },
          "interaction": {
            "dragNodes": true,
            "dragView": true,
            "zoomView": true
          },
          "edges": {
                        "arrows": {
                            "to": { "enabled": false },
                            "from": { "enabled": false }
                        },
            "smooth": {
                            "enabled": false
            }
          }
        }
        ''')

        net.write_html(output_file)
        self._inject_event_object_interactive_js(output_file, stats_df)
        self._log(f"Object Role Ontology (ORO) graph saved to {output_file}")

    def visualize_event_object_schema(self, stats_df: pd.DataFrame, output_file: str = "event_object_schema_graph.html"):
        """Backward-compatible alias for visualize_object_role_ontology_graph()."""
        self.visualize_object_role_ontology_graph(stats_df, output_file)

    def _inject_event_object_interactive_js(self, filepath, stats_df: pd.DataFrame):
        """Inject sidebar/table interaction for the Object Role Ontology (ORO) graph."""
        json_stats = stats_df.to_json(orient='records')

        try:
            css = (self.template_dir / "event_object_viz.css").read_text(encoding='utf-8')
            html_sidebar = (self.template_dir / "event_object_sidebar.html").read_text(encoding='utf-8')
            js = (self.template_dir / "event_object_viz.js").read_text(encoding='utf-8')
        except FileNotFoundError as e:
            self._log(f"Warning: Could not load ORO graph visualization templates. Error: {e}")
            return

        custom_content = f"""
        <style>{css}</style>
        {html_sidebar}
        <script>
            var eventObjectData = {json_stats};
            {js}
        </script>
        """

        with open(filepath, 'r', encoding='utf-8') as f:
            html_content = f.read()

        if "</body>" in html_content:
            new_html = html_content.replace("</body>", f"{custom_content}\n</body>")
        else:
            new_html = html_content + custom_content

        with open(filepath, 'w', encoding='utf-8') as f:
            f.write(new_html)

    def _calculate_aggregated_oig(self, schema_df):
        """Calculates Aggregated Object Interaction Graph (AOG) edges."""
        agg_rows = []

        df_w_idx = schema_df.copy()
        if 'id' not in df_w_idx.columns:
            df_w_idx['id'] = df_w_idx.index

        groups = df_w_idx.groupby(['otype1', 'otype2'])

        for (src, tgt), group in groups:
            min_ab = int(group['ABCardinalityMin'].min())
            max_ab = int(group['ABCardinalityMax'].max())
            min_ba = int(group['BACardinalityMin'].min())
            max_ba = int(group['BACardinalityMax'].max())

            agg_ab = f"{min_ab}..{max_ab}"
            agg_ba = f"{min_ba}..{max_ba}"

            event_types = sorted(group['viatype'].unique())
            label = f"{len(event_types)} Event Types" if len(event_types) > 1 else event_types[0]

            pop1 = group.iloc[0]['otype1_total_pop']
            pop2 = group.iloc[0]['otype2_total_pop']
            part_pop1 = group['otype1_part_pop'].max()
            part_pop2 = group['otype2_part_pop'].max()

            agg_rows.append({
                'id': f"agg_{src}_{tgt}",
                'from': src,
                'to': tgt,
                'label': f"{label}\n{agg_ab} : {agg_ba}",
                'viatype': label,
                'ABCardinalityMin': min_ab,
                'ABCardinalityMax': max_ab,
                'BACardinalityMin': min_ba,
                'BACardinalityMax': max_ba,
                'otype1': src,
                'otype2': tgt,
                'otype1_total_pop': pop1,
                'otype2_total_pop': pop2,
                'otype1_part_pop': part_pop1,
                'otype2_part_pop': part_pop2,
                'child_ids': group['id'].tolist()
            })

        return pd.DataFrame(agg_rows)

    def _calculate_aggregated_schema(self, schema_df):
        """Backward-compatible alias for _calculate_aggregated_oig()."""
        return self._calculate_aggregated_oig(schema_df)

    def _inject_interactive_js(self, filepath, schema_df):
        """Injects custom CSS, HTML, and JS, along with OIG and AOG data."""

        df_detailed = schema_df.copy()
        df_detailed['id'] = df_detailed.index
        json_detailed = df_detailed.to_json(orient='records')

        df_agg = self._calculate_aggregated_oig(df_detailed)
        json_agg = df_agg.to_json(orient='records')

        try:
            css = (self.template_dir / "schema_viz.css").read_text(encoding='utf-8')
            html_sidebar = (self.template_dir / "schema_sidebar.html").read_text(encoding='utf-8')
            js = (self.template_dir / "schema_viz.js").read_text(encoding='utf-8')
        except FileNotFoundError as e:
            self._log(f"Warning: Could not load visualization templates. Error: {e}")
            return

        with open(filepath, 'r', encoding='utf-8') as f:
            html_content = f.read()

        custom_content = f"""
        <style>{css}</style>
        {html_sidebar}
        <script>
            var schemaData = {json_detailed};
            var aggSchemaData = {json_agg};
            {js}
        </script>
        """

        if "</body>" in html_content:
            new_html = html_content.replace("</body>", f"{custom_content}\n</body>")
        else:
            new_html = html_content + custom_content

        with open(filepath, 'w', encoding='utf-8') as f:
            f.write(new_html)


class OCELSchemaInferrer:
    """
    A class to infer Object Interaction Graphs (OIG) and cardinalities 
    from an OCEL 2.0 JSON file using DuckDB for processing, and generating ORO construction mappings
    for Ontop to enable SPARQL querying of the inferred object role ontology.
    """

    def __init__(
        self, 
        ocel_json_path: str, 
        output_dir: str = None,
        ontop_sparql_endpoint: str = "http://ontop:8080/sparql",
        ontop_mapping_dir: str = None,
        verbose: bool = False
    ):
        """
        Initialize the inferrer with Ontop/SPARQL support.
        
        Args:
            ocel_json_path (str): Path to the input OCEL2 JSON file.
            output_dir (str, optional): Directory to save intermediate parquet/db files. 
                                        Defaults to the same directory as input.
            ontop_sparql_endpoint (str): URL of the Ontop SPARQL endpoint.
            ontop_mapping_dir (str): Directory where Ontop mapping files are stored (host path).
                                     Defaults to 'input/' directory in the workspace root.
        """
        self.input_path = Path(ocel_json_path)
        
        if output_dir:
            self.output_dir = Path(output_dir)
        else:
            self.output_dir = self.input_path.parent
            
        self.output_dir.mkdir(parents=True, exist_ok=True)
        
        # Ontop configuration
        self.sparql_endpoint = ontop_sparql_endpoint
        
        # Default ontop_mapping_dir to workspace 'input/' directory if not specified
        if ontop_mapping_dir is None:
            # Find workspace root by going up from current script directory
            workspace_root = Path(__file__).parent
            ontop_mapping_dir = workspace_root / "input"
        
        self.ontop_mapping_dir = Path(ontop_mapping_dir)
        self.ontop_mapping_dir.mkdir(parents=True, exist_ok=True)
        
        # Define output paths derived from filename
        stem = self.input_path.stem
        self.db_path = self.output_dir / f"{stem}.duckdb"
        
        # All datasets use the same fixed filenames in the staging directory
        self.staging_dir = self.ontop_mapping_dir / "staging"
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        
        self.obda_mapping_file = self.staging_dir / "ocel_mapping.obda"
        self.obda_template_file = self.staging_dir / "ocel_mapping_template.obda"
        self.properties_file = self.staging_dir / "ocel.properties"
        self.lenses_file = self.staging_dir / "ocel_lenses.json"
        
        self.verbose = verbose
        self.visualizer = OCELSchemaVisualizer(log_fn=self._log)
        
        # Internal state
        self.object_types = []
        self.sparql_wrapper = None
        self._custom_template = None

    def _log(self, message: str) -> None:
        if self.verbose:
            print(message)

    def _log_basic(self, message: str) -> None:
        print(message)

    def _cleanup_duckdb_files(self) -> None:
        """
        Clean up all DuckDB-related files (database, WAL, and temporary files).
        This prevents issues with corrupted state from previous crashes.
        """
        import glob
        import shutil
        
        # Remove main database file
        if self.db_path.exists():
            try:
                os.remove(self.db_path)
                self._log(f"Removed existing database: {self.db_path}")
            except Exception as e:
                self._log(f"Warning: Could not remove {self.db_path}: {e}")
        
        # Remove WAL file
        wal_path = Path(str(self.db_path) + ".wal")
        if wal_path.exists():
            try:
                os.remove(wal_path)
                self._log(f"Removed WAL file: {wal_path}")
            except Exception as e:
                self._log(f"Warning: Could not remove {wal_path}: {e}")
        
        # Remove temporary directory
        tmp_path = Path(str(self.db_path) + ".tmp")
        if tmp_path.exists():
            try:
                shutil.rmtree(tmp_path)
                self._log(f"Removed tmp directory: {tmp_path}")
            except Exception as e:
                self._log(f"Warning: Could not remove {tmp_path}: {e}")

    def run_inference(self, keep_db: bool = True, update_oro_artifacts: bool = True) -> pd.DataFrame:
        """
        Main execution method using DuckDB.
        1. Loads and preprocesses OCEL data from JSON.
        2. Loads data directly into DuckDB from pandas DataFrames.
        3. Derives OIG relationships and cardinality statistics.
        4. Returns OIG with cardinalities.
        
        Args:
            keep_db (bool): If False, deletes the .duckdb file after processing.
            update_oro_artifacts (bool): If True, regenerate shared ORO mapping/properties
                artifacts for Ontop. Set to False for runs where SPARQL/ORO querying
                is not needed, to avoid overwriting shared staging artifacts.
            
        Returns:
            pd.DataFrame: The inferred OIG with cardinalities.
        """
        start_time = time.perf_counter()
        self._log_basic(f"--- Starting Inference for {self.input_path.name} (with Ontop/SPARQL) ---")
        
        # 1. Load and Transform
        self._log("Loading and transforming OCEL data...")
        events_df, e2o_df = self._load_and_transform()
        
        # 2. Initialize DuckDB and create base tables from DataFrames
        self._log("Initializing DuckDB and loading data...")
        self._cleanup_duckdb_files()
            
        con = duckdb.connect(database=str(self.db_path), read_only=False)
        try:
            self._init_db_tables(con, events_df, e2o_df)
            # Verify tables have data
            self._verify_duckdb_tables(con)
        finally:
            con.close()
        
        
        # 3. Infer the OIG and cardinality statistics
        self._log("Running OIG inference...")
        schema_df = self._calculate_cardinalities()
        
        elapsed_seconds = time.perf_counter() - start_time
        self._log_basic(
            f"Inference completed for {len(events_df)} events in {elapsed_seconds:.2f} seconds."
        )
        
        # 4. Initialize SPARQL wrapper
        self._init_sparql_wrapper()
        
        # 5. Generate and setup ORO construction mappings + lens template
        if update_oro_artifacts:
            self._log("\nGenerating dynamic ORO construction mappings for Ontop...")
            self._generate_obda_mappings()
            self._generate_ontop_lenses_template()
        else:
            self._log("\nSkipping ORO construction artifact generation for this run.")
        
    
        
        return schema_df

    def query_sparql(self, sparql_query: str) -> pd.DataFrame:
        """
        Execute a SPARQL query against the Ontop endpoint.
        
        Args:
            sparql_query (str): The SPARQL query to execute
            
        Returns:
            pd.DataFrame: Results as a pandas DataFrame
        """
        if self.sparql_wrapper is None:
            raise RuntimeError("SPARQL wrapper not initialized. Run run_inference() first.")

        max_attempts = 3
        for attempt in range(1, max_attempts + 1):
            self.sparql_wrapper.setQuery(sparql_query)
            try:
                results = self.sparql_wrapper.query().convert()

                # Convert SPARQL JSON results to DataFrame
                bindings = results.get('results', {}).get('bindings', [])
                if not bindings:
                    return pd.DataFrame()

                # Extract variables and values
                data = {}
                for binding in bindings:
                    for var, value_obj in binding.items():
                        if var not in data:
                            data[var] = []
                        data[var].append(value_obj.get('value'))

                return pd.DataFrame(data)
            except Exception as e:
                error_text = str(e).lower()
                is_transient_connection_issue = any(
                    token in error_text
                    for token in [
                        "connection refused",
                        "failed to establish a new connection",
                        "temporarily unavailable",
                        "timed out",
                        "remote end closed"
                    ]
                )

                if is_transient_connection_issue and attempt < max_attempts:
                    wait_seconds = 2 * attempt
                    self._log(
                        f"Transient SPARQL connectivity issue (attempt {attempt}/{max_attempts}): {e}. "
                        f"Retrying in {wait_seconds}s..."
                    )
                    time.sleep(wait_seconds)
                    self._init_sparql_wrapper()
                    continue

                self._log(f"Error executing SPARQL query: {e}")
                raise

            raise RuntimeError("SPARQL query failed after retry attempts.")

    def test_sparql_connection(self) -> bool:
        """
        Test the connection to the Ontop SPARQL endpoint.
        
        Returns:
            bool: True if connection is successful, False otherwise
        """
        try:
            self._init_sparql_wrapper()
            test_query = "SELECT (COUNT(*) as ?count) WHERE { ?s ?p ?o } LIMIT 1"
            self.sparql_wrapper.setQuery(test_query)
            result = self.sparql_wrapper.query().convert()
            self._log("✓ Successfully connected to SPARQL endpoint")
            return True
        except Exception as e:
            self._log(f"✗ Failed to connect to SPARQL endpoint: {e}")
            return False

    def regenerate_and_reload(self):
        """
        Regenerate the ORO construction mapping and properties files.
        
        After calling this, you MUST restart Ontop from the host terminal:
            docker-compose -f .devcontainer/docker-compose.yml restart ontop
            sleep 15
        
        Then re-run your inference.
        """
        self._log("\nRegenerating ORO construction mappings...")
        self._generate_obda_mappings()
        self._generate_ontop_lenses_template()
        
        self._log("\n" + "="*70)
        self._log("⚠ IMPORTANT: Restart Ontop to load the new ORO construction mappings")
        self._log("="*70)
        self._log("\nFrom your HOST terminal (not inside the container), run:")
        self._log("\n  docker-compose -f .devcontainer/docker-compose.yml restart ontop")
        self._log("  sleep 15")
        self._log("\nThen re-run your inference code.")
        self._log("="*70)
        
        # Clear cached SPARQL wrapper so it will reconnect
        self.sparql_wrapper = None

    def _init_sparql_wrapper(self):
        """Initialize the SPARQL wrapper for the Ontop endpoint."""
        self.sparql_wrapper = SPARQLWrapper(self.sparql_endpoint)
        self.sparql_wrapper.setReturnFormat(SPARQL_JSON)
        self._log(f"Connected to SPARQL endpoint: {self.sparql_endpoint}")

    def get_default_ontological_role_categories(self) -> List[OntologicalRoleCategory]:
        """
        Get predefined ontological role categories expressed as SPARQL rules over the VKG.

        Returns:
            List[OntologicalRoleCategory]: Category definitions with inference and
            parameterized counterexample queries.
        """
        prefixes = """
PREFIX ex: <http://www.example.com/>
PREFIX ocel: <https://stl.mie.utoronto.ca/ontologies/ocel/>
PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
""".strip()

        creation_infer = f"""
{prefixes}
SELECT ?role ?activity ?otype ?partPop ?earliestPop
WHERE {{
  {{
    SELECT ?role ?activity ?otype ?partPop (COUNT(DISTINCT ?obj) AS ?earliestPop)
    WHERE {{
      ?role a ex:EventObjectRole ;
            ex:playsRoleIn ?activity ;
            ex:isRoleOf ?otype ;
            ex:participationPopulation ?partPop .
      ?obj rdf:type ?otype ;
           ocel:earliestEvent ?ev .
      ?ev ocel:hasActivity ?activity .
    }}
    GROUP BY ?role ?activity ?otype ?partPop
  }}
  FILTER(?partPop = ?earliestPop)
}}
ORDER BY ?activity ?otype
""".strip()

        creation_counterexample = f"""
{prefixes}
SELECT ?obj ?expectedActivity ?actualFirstActivity ?firstEvent
WHERE {{
  VALUES (?obj ?expectedActivity) {{ ($OBJECT_IRI$ $ACTIVITY_IRI$) }}
  ?obj ocel:earliestEvent ?firstEvent .
  ?firstEvent ocel:hasActivity ?actualFirstActivity .
  FILTER(?actualFirstActivity != ?expectedActivity)
}}
""".strip()

        closure_infer = f"""
{prefixes}
SELECT ?role ?activity ?otype ?partPop ?latestPop
WHERE {{
  {{
    SELECT ?role ?activity ?otype ?partPop (COUNT(DISTINCT ?obj) AS ?latestPop)
    WHERE {{
      ?role a ex:EventObjectRole ;
            ex:playsRoleIn ?activity ;
            ex:isRoleOf ?otype ;
            ex:participationPopulation ?partPop .
      ?obj rdf:type ?otype ;
           ocel:latestEvent ?ev .
      ?ev ocel:hasActivity ?activity .
    }}
    GROUP BY ?role ?activity ?otype ?partPop
  }}
  FILTER(?partPop = ?latestPop)
}}
ORDER BY ?activity ?otype
""".strip()

        closure_counterexample = f"""
{prefixes}
SELECT ?obj ?expectedActivity ?actualLastActivity ?lastEvent
WHERE {{
  VALUES (?obj ?expectedActivity) {{ ($OBJECT_IRI$ $ACTIVITY_IRI$) }}
  ?obj ocel:latestEvent ?lastEvent .
  ?lastEvent ocel:hasActivity ?actualLastActivity .
  FILTER(?actualLastActivity != ?expectedActivity)
}}
""".strip()

        single_use_infer = f"""
{prefixes}
SELECT ?role ?activity ?otype ?globalMin ?globalMax
WHERE {{
  ?role a ex:EventObjectRole ;
        ex:playsRoleIn ?activity ;
        ex:isRoleOf ?otype ;
        ex:objectRoleMinCardinality ?globalMin ;
        ex:objectRoleMaxCardinality ?globalMax .
  FILTER(?globalMax <= 1)
}}
ORDER BY ?activity ?otype
""".strip()

        single_use_counterexample = f"""
{prefixes}
SELECT ?obj ?activity (COUNT(DISTINCT ?ev) AS ?numEvents)
WHERE {{
  VALUES (?obj ?activity) {{ ($OBJECT_IRI$ $ACTIVITY_IRI$) }}
  ?ev ocel:involves ?obj ;
      ocel:hasActivity ?activity .
}}
GROUP BY ?obj ?activity
HAVING(COUNT(DISTINCT ?ev) > 1)
""".strip()

        resource_like_infer = f"""
{prefixes}
SELECT ?role ?activity ?otype ?globalMin ?globalMax
WHERE {{
  ?role a ex:EventObjectRole ;
        ex:playsRoleIn ?activity ;
        ex:isRoleOf ?otype ;
        ex:objectRoleMinCardinality ?globalMin ;
        ex:objectRoleMaxCardinality ?globalMax .
  FILTER(?globalMax > 1)
}}
ORDER BY ?activity ?otype
""".strip()

        resource_like_counterexample = f"""
{prefixes}
SELECT ?obj ?activity (COUNT(DISTINCT ?ev) AS ?numEvents)
WHERE {{
  VALUES (?obj ?activity) {{ ($OBJECT_IRI$ $ACTIVITY_IRI$) }}
  ?ev ocel:involves ?obj ;
      ocel:hasActivity ?activity .
}}
GROUP BY ?obj ?activity
HAVING(COUNT(DISTINCT ?ev) <= 1)
""".strip()

        return [
            OntologicalRoleCategory(
                name="creation_role",
                infer_query=creation_infer,
                counterexample_query_template=creation_counterexample,
                description="Objects participating in activity are exactly those whose trace starts there."
            ),
            OntologicalRoleCategory(
                name="closure_role",
                infer_query=closure_infer,
                counterexample_query_template=closure_counterexample,
                description="Objects participating in activity are exactly those whose trace ends there."
            ),
            OntologicalRoleCategory(
                name="single_use_role",
                infer_query=single_use_infer,
                counterexample_query_template=single_use_counterexample,
                description="Per-object participation in activity is at most once."
            ),
            OntologicalRoleCategory(
                name="resource_like_role",
                infer_query=resource_like_infer,
                counterexample_query_template=resource_like_counterexample,
                description="Objects can participate more than once in the activity role."
            )
        ]

    def categorize_roles_by_ontology(
        self,
        categories: Optional[List[OntologicalRoleCategory]] = None
    ) -> pd.DataFrame:
        """
        Categorize EventObjectRole instances into ontological categories by running
        predefined SPARQL inference queries against the VKG.

        Args:
            categories (List[OntologicalRoleCategory], optional): Custom category
                definitions. Defaults to get_default_ontological_role_categories().

        Returns:
            pd.DataFrame: Rows inferred for each category. Includes `category` column.
            Prints query runtime (seconds) for each category query.
        """
        if self.sparql_wrapper is None:
            raise RuntimeError("SPARQL wrapper not initialized. Run run_inference() first.")

        category_defs = categories or self.get_default_ontological_role_categories()
        result_frames: List[pd.DataFrame] = []

        for category in category_defs:
            query_start_time = time.perf_counter()
            inferred_df = self.query_sparql(category.infer_query)
            elapsed_seconds = time.perf_counter() - query_start_time
            self._log_basic(
                f"[ontology-role] {category.name} query took {elapsed_seconds:.4f} seconds"
            )

            if inferred_df.empty:
                continue

            inferred_df.insert(0, "category", category.name)
            result_frames.append(inferred_df)

        if not result_frames:
            return pd.DataFrame(columns=["category", "role", "activity", "otype"])

        return pd.concat(result_frames, ignore_index=True)

    def print_avg_ontology_role_query_times(
        self,
        categories: Optional[List[OntologicalRoleCategory]] = None,
        runs_per_query: int = 1
    ) -> pd.DataFrame:
        """
        Execute each ontology role inference query multiple times and print average runtime.

        Args:
            categories (List[OntologicalRoleCategory], optional): Custom category
                definitions. Defaults to get_default_ontological_role_categories().
            runs_per_query (int): Number of executions per query for averaging.

        Returns:
            pd.DataFrame: Runtime summary with one row per category query.
        """
        if self.sparql_wrapper is None:
            raise RuntimeError("SPARQL wrapper not initialized. Run run_inference() first.")

        if runs_per_query < 1:
            raise ValueError("runs_per_query must be >= 1")

        category_defs = categories or self.get_default_ontological_role_categories()
        summary_rows = []

        self._log_basic(
            f"Average ontology role query runtimes (runs per query: {runs_per_query})"
        )

        for category in category_defs:
            durations = []

            for _ in range(runs_per_query):
                start_time = time.perf_counter()
                self.query_sparql(category.infer_query)
                durations.append(time.perf_counter() - start_time)

            avg_seconds = sum(durations) / len(durations)
            min_seconds = min(durations)
            max_seconds = max(durations)

            self._log_basic(
                f"  - {category.name}: avg={avg_seconds:.4f}s "
                f"(min={min_seconds:.4f}s, max={max_seconds:.4f}s)"
            )

            summary_rows.append({
                "category": category.name,
                "runs": runs_per_query,
                "avg_seconds": avg_seconds,
                "min_seconds": min_seconds,
                "max_seconds": max_seconds
            })

        return pd.DataFrame(summary_rows)

    def get_role_category_counterexamples(
        self,
        category_name: str,
        object_id: str,
        activity: str,
        categories: Optional[List[OntologicalRoleCategory]] = None
    ) -> pd.DataFrame:
        """
        Execute the category-specific counterexample query for one object and activity.

        Args:
            category_name (str): Category to evaluate.
            object_id (str): Object identifier (local ID for ex: namespace, e.g. `o1`).
            activity (str): Activity name (local name for ocel: namespace, e.g. `Create_Order`).
            categories (List[OntologicalRoleCategory], optional): Custom category definitions.

        Returns:
            pd.DataFrame: Counterexample rows (empty means no violation found by that query).
        """
        if self.sparql_wrapper is None:
            raise RuntimeError("SPARQL wrapper not initialized. Run run_inference() first.")

        category_defs = categories or self.get_default_ontological_role_categories()
        category_map = {cat.name: cat for cat in category_defs}

        if category_name not in category_map:
            available = ", ".join(sorted(category_map.keys()))
            raise ValueError(f"Unknown category '{category_name}'. Available categories: {available}")

        category = category_map[category_name]
        object_iri = self._coerce_prefixed_or_iri(object_id, default_prefix="ex")
        activity_iri = self._coerce_prefixed_or_iri(activity, default_prefix="ocel")

        counterexample_query = (
            category.counterexample_query_template
            .replace("$OBJECT_IRI$", object_iri)
            .replace("$ACTIVITY_IRI$", activity_iri)
        )
        return self.query_sparql(counterexample_query)

    @staticmethod
    def _coerce_prefixed_or_iri(value: str, default_prefix: str) -> str:
        """Normalize a value into a SPARQL token (IRI or prefixed name)."""
        if value.startswith("<") and value.endswith(">"):
            return value
        if value.startswith("http://") or value.startswith("https://"):
            return f"<{value}>"
        if ":" in value:
            return value
        return f"{default_prefix}:{value}"



    def _generate_obda_mappings(self, custom_mapping_template: Optional[Dict] = None):
        """
        Generate OBDA mappings for the OCEL data structures.

        Default behavior reads from an external OBDA template file and expands
        the {{otype}} placeholder block for each object type.
        
        Args:
            custom_mapping_template (Dict, optional): Custom mapping template to use.
                If provided (or previously set via set_custom_mapping_template),
                falls back to the legacy dictionary-based mapping builder.
        """
        template_override = custom_mapping_template or self._custom_template

        if template_override is not None:
            mapping_template = {
                "prefixes": dict(template_override.get("prefixes", {})),
                "mappings": dict(template_override.get("mappings", {}))
            }

            for otype in self.object_types:
                mapping_id = f"objects_type_{otype}"
                mapping_template["mappings"][mapping_id] = {
                    "target": f"ex:{{object_id}} a ex:otype_{otype} .",
                    "source": f"SELECT object_id FROM obj_{otype}"
                }

            obda_content = self._build_obda_content(mapping_template)
            self._log("Using legacy dictionary template for ORO construction mapping generation")
        else:
            obda_content = self._build_obda_content_from_template_file()
            self._log(f"Using ORO construction mapping template file: {self.obda_template_file}")
        
        # Write to file
        self.obda_mapping_file.write_text(obda_content, encoding='utf-8')
        self._log(f"✓ ORO construction mappings written to {self.obda_mapping_file}")
        self._log(f"  File size: {len(obda_content)} bytes")
        

        properties_content = self._build_properties_content()
        self.properties_file.write_text(properties_content, encoding='utf-8')
        self._log(f"✓ Properties file written to {self.properties_file}")
        self._log(f"  File size: {len(properties_content)} bytes")
        
        # Print the database URL for debugging
        lines = properties_content.split('\n')
        for line in lines:
            if 'jdbc.url' in line:
                self._log(f"  Database URL: {line.split('=')[1] if '=' in line else 'N/A'}")

    def _build_obda_content_from_template_file(self) -> str:
        """Load ORO construction mapping template from file and expand per-object-type mapping blocks."""
        if not self.obda_template_file.exists():
            raise FileNotFoundError(
                f"ORO construction mapping template not found: {self.obda_template_file}. "
                "Create this file with a placeholder mapping block containing {{otype}}."
            )

        template_text = self.obda_template_file.read_text(encoding='utf-8')
        return self._expand_obda_otype_placeholders(template_text)

    def _expand_obda_otype_placeholders(self, template_text: str) -> str:
        """
        Expand contiguous template lines containing {{otype}} once per object type.
        """
        lines = template_text.splitlines()
        expanded_lines = []
        i = 0

        while i < len(lines):
            if "{{otype}}" in lines[i]:
                block = []
                while i < len(lines) and "{{otype}}" in lines[i]:
                    block.append(lines[i])
                    i += 1

                for idx, otype in enumerate(self.object_types):
                    for block_line in block:
                        expanded_lines.append(block_line.replace("{{otype}}", otype))
                    if idx < len(self.object_types) - 1:
                        expanded_lines.append("")
            else:
                expanded_lines.append(lines[i])
                i += 1

        trailing_newline = "\n" if template_text.endswith("\n") else ""
        return "\n".join(expanded_lines) + trailing_newline

    def _generate_ontop_lenses_template(self):
        """
        Generate a template Ontop lenses JSON file for optional use.
        The template is safe by default (pass-through BasicLens definitions).
        """
        template = self._build_lenses_template()
        self.lenses_file.write_text(json.dumps(template, indent=2), encoding='utf-8')
        self._log(f"✓ Lenses template written to {self.lenses_file}")
        self._log(f"  File size: {self.lenses_file.stat().st_size} bytes")

    def _build_lenses_template(self) -> Dict:
        """Build a lenses template by loading from a JSON template file."""
        
        # Load the lens template from the staging directory
        template_file = self.staging_dir / "lens_template.json"
        
        if not template_file.exists():
            self._log(f"Warning: Lens template file not found at {template_file}")
            self._log(f"Creating a default lens structure...")
            return self._create_default_lens_template()
        
        with open(template_file, 'r') as f:
            template = json.load(f)
        
        return template
    
    def _create_default_lens_template(self) -> Dict:
        """Create a default lens template structure if none is provided."""
        return {
            "relations": [
                {
                    "name": "lens_log_events",
                    "baseRelation": ["\"log_events\""],
                    "filterExpression": "",
                    "columns": {
                        "added": [],
                        "hidden": []
                    },
                    "uniqueConstraints": {
                        "added": [
                            {
                                "name": "pk_log_events",
                                "determinants": ["\"eid\""],
                                "isPrimaryKey": True
                            }
                        ]
                    },
                    "otherFunctionalDependencies": {
                        "added": []
                    },
                    "foreignKeys": {
                        "added": []
                    },
                    "nonNullConstraints": {
                        "added": []
                    },
                    "type": "BasicLens"
                },
                {
                    "name": "lens_log_e2o",
                    "baseRelation": ["\"log_e2o\""],
                    "filterExpression": "",
                    "columns": {
                        "added": [],
                        "hidden": []
                    },
                    "uniqueConstraints": {
                        "added": [
                            {
                                "name": "pk_log_e2o",
                                "determinants": ["\"eid\"", "\"object_id\""],
                                "isPrimaryKey": True
                            }
                        ]
                    },
                    "otherFunctionalDependencies": {
                        "added": []
                    },
                    "foreignKeys": {
                        "added": [
                            {
                                "name": "fk_log_e2o_log_events",
                                "from": ["\"eid\""],
                                "to": {
                                    "relation": "lens_log_events",
                                    "columns": ["\"eid\""]
                                }
                            }
                        ]
                    },
                    "nonNullConstraints": {
                        "added": []
                    },
                    "type": "BasicLens"
                },
                {
                    "name": "lens_log_o2o",
                    "baseRelation": ["\"log_o2o\""],
                    "filterExpression": "",
                    "columns": {
                        "added": [],
                        "hidden": []
                    },
                    "uniqueConstraints": {
                        "added": [
                            {
                                "name": "pk_log_o2o",
                                "determinants": ["\"oid1\"", "\"oid2\"", "\"event_id\""],
                                "isPrimaryKey": True
                            }
                        ]
                    },
                    "otherFunctionalDependencies": {
                        "added": []
                    },
                    "foreignKeys": {
                        "added": [
                            {
                                "name": "fk_log_o2o_log_events",
                                "from": ["\"event_id\""],
                                "to": {
                                    "relation": "lens_log_events",
                                    "columns": ["\"eid\""]
                                }
                            }
                        ]
                    },
                    "nonNullConstraints": {
                        "added": []
                    },
                    "type": "BasicLens"
                },
                {
                    "name": "lens_log_o2o_detailed",
                    "baseRelation": ["\"log_o2o_detailed\""],
                    "filterExpression": "",
                    "columns": {
                        "added": [],
                        "hidden": []
                    },
                    "uniqueConstraints": {
                        "added": [
                            {
                                "name": "pk_log_o2o_detailed",
                                "determinants": ["\"oid1\"", "\"oid2\"", "\"event_id\""],
                                "isPrimaryKey": True
                            }
                        ]
                    },
                    "otherFunctionalDependencies": {
                        "added": []
                    },
                    "foreignKeys": {
                        "added": [
                            {
                                "name": "fk_log_o2o_detailed_log_events",
                                "from": ["\"event_id\""],
                                "to": {
                                    "relation": "lens_log_events",
                                    "columns": ["\"eid\""]
                                }
                            },
                            {
                                "name": "fk_log_o2o_detailed_log_o2o",
                                "from": ["\"oid1\"", "\"oid2\"", "\"event_id\""],
                                "to": {
                                    "relation": "lens_log_o2o",
                                    "columns": ["\"oid1\"", "\"oid2\"", "\"event_id\""]
                                }
                            }
                        ]
                    },
                    "nonNullConstraints": {
                        "added": []
                    },
                    "type": "BasicLens"
                }
            ]
        }

    def set_custom_mapping_template(self, mapping_template: Dict) -> None:
        """
        Set a custom OBDA mapping template that will be used for the next inference run.
        
        Args:
            mapping_template (Dict): A dictionary with 'prefixes' and 'mappings' keys.
                Example structure:
                {
                    'prefixes': {
                        'ex': 'http://www.example.com/',
                        'ocel': 'https://stl.mie.utoronto.ca/ontologies/ocel/'
                    },
                    'mappings': {
                        'events': {
                            'target': 'ex:{eid} a ocel:Event ; ...',
                            'source': 'SELECT * FROM log_events'
                        },
                        ...
                    }
                }
        """
        self._custom_template = mapping_template
        self._log(f"Custom mapping template set with {len(mapping_template.get('mappings', {}))} mappings")

    def get_default_mapping_template(self) -> Dict:
        """
        Get the default OCEL to RDF mapping template for customization.
        Useful for users who want to modify the defaults.
        
        Returns:
            Dict: The default mapping template
        """
        return self._get_default_mapping_template()

    def _get_default_mapping_template(self) -> Dict:
        """
        Get the default OCEL to RDF mapping template.
        Returns a template that can be customized.
        """
        return {
            "prefixes": {
                "ex": "http://www.example.com/",
                "ocel": "https://stl.mie.utoronto.ca/ontologies/ocel/",
                "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
                "rdfs": "http://www.w3.org/2000/01/rdf-schema#",
                "xsd": "http://www.w3.org/2001/XMLSchema#"
            },
            "mappings": {
                "events": {
                    "target": "ex:{eid} a ocel:Event ; ocel:hasActivity ocel:{activity} ; ocel:timestamp {timestamp}^^xsd:dateTime .",
                    "source": "SELECT * FROM log_events"
                },
                "e2o": {
                    "target": "ex:{eid} ocel:involves ex:{object_id} .",
                    "source": "SELECT eid, object_id FROM log_e2o"
                },
                "objects": {
                    "target": "ex:{object_id} a ocel:Object ; ocel:earliestEvent ex:{earliest_event_id} ; ocel:latestEvent ex:{latest_event_id} .",
                    "source": "SELECT object_id, earliest_event_id, latest_event_id FROM objects"
                },
                "o2o_consolidated": {
                    "target": "ex:o2o_{oid1}_{oid2}_{event_id} a ocel:ObjectRelationship ; ocel:relatesA ex:{oid1} ; ocel:relatesB ex:{oid2} ; ocel:viaEvent ex:{event_id} .",
                    "source": "SELECT oid1, oid2, event_id FROM o2o"
                }
            }
        }

    def _build_obda_content(self, mapping_template: Dict) -> str:
        """Build the OBDA file content from a mapping template."""
        lines = []
        
        # Prefix declarations
        lines.append("[PrefixDeclaration]")
        for prefix, uri in mapping_template["prefixes"].items():
            lines.append(f"{prefix}:\t\t{uri}")
        
        lines.append("\n[MappingDeclaration] @collection [[")
        
        # Mappings
        for mapping_id, mapping_def in mapping_template["mappings"].items():
            lines.append(f"\nmappingId\t{mapping_id}")
            lines.append(f"target\t\t{mapping_def['target']}")
            lines.append(f"source\t\t{mapping_def['source']}")
        
        lines.append("\n]]")
        
        return "\n".join(lines)

    def _build_properties_content(self) -> str:
        """
        Build the properties file content for DuckDB
        Converts database path to be accessible from within the Ontop container.
        """
        # Convert to absolute path inside Ontop container
        # The input directory is mounted at /opt/ontop/input in the container
        # So we need to convert relative paths like "input/data/bpi17/bpi17.duckdb"
        # to "/opt/ontop/input/data/bpi17/bpi17.duckdb"
        
        db_path_str = str(self.db_path)
        
        # If path starts with "input/", prepend the container mount point
        if db_path_str.startswith("input/"):
            db_path_container = f"/opt/ontop/{db_path_str}"
        elif db_path_str.startswith("/workspace/input/"):
            # If absolute path, replace /workspace/input with /opt/ontop/input
            db_path_container = db_path_str.replace("/workspace/input", "/opt/ontop/input")
        else:
            # Fallback to absolute path
            db_path_container = os.path.abspath(db_path_str).replace("/workspace/input", "/opt/ontop/input")
        
        db_url = f"jdbc:duckdb:{db_path_container}"
        
        content = f"""# OCEL Schema Inferrer - Auto-generated properties
# Database Connection for DuckDB
jdbc.url={db_url}
jdbc.driver=org.duckdb.DuckDBDriver
jdbc.user=
jdbc.password=

# Ontop Settings
ontop.exposeSystemTables=false
ontop.cardinalityEstimationLoggingEnabled=false
"""
        return content

    def _calculate_cardinalities(self) -> pd.DataFrame:
        """
        Run DuckDB queries to calculate O2O cardinalities.
        """
        # Execute SPARQL queries to compute cardinalities
        # No need for DuckDB preprocessing - SPARQL queries work directly on the RDF graph
        schema_df = self._execute_cardinality_queries(None)
        
        return schema_df

    def _debug_sparql_structure(self):
        """
        Run diagnostic SPARQL queries to understand the RDF data structure.
        Helps identify issues with mappings.
        """
        self._log("\n1. Testing basic SPARQL connectivity...")
        try:
            test_query = "SELECT (COUNT(*) as ?count) WHERE { ?s ?p ?o } LIMIT 1"
            result = self.query_sparql(test_query)
            if not result.empty:
                self._log(f"   ✓ SPARQL endpoint is working. Triple count: {result.iloc[0, 0] if len(result) > 0 else 'N/A'}")
            else:
                self._log("   ✗ No data returned from endpoint")
        except Exception as e:
            self._log(f"   ✗ SPARQL query failed: {e}")
            return
        
        self._log("\n2. Checking for Event instances...")
        event_query = '''
        PREFIX ex: <http://www.example.com/>
        PREFIX ocel: <https://stl.mie.utoronto.ca/ontologies/ocel/>
        SELECT (COUNT(DISTINCT ?event) as ?count) WHERE {
            ?event a ocel:Event .
        }
        '''
        try:
            result = self.query_sparql(event_query)
            count = result.iloc[0, 0] if not result.empty else 0
            self._log(f"   Found {count} Event instances")
            if count == 0:
                self._log("   → Checking alternative Event patterns...")
                alt_query = "SELECT ?s WHERE { ?s ?p <https://stl.mie.utoronto.ca/ontologies/ocel/Event> } LIMIT 5"
                alt_result = self.query_sparql(alt_query)
                self._log(f"     Alternative search returned {len(alt_result)} results")
        except Exception as e:
            self._log(f"   Error querying Events: {e}")
        
        self._log("\n3. Checking for Object instances...")
        obj_query = '''
        PREFIX ex: <http://www.example.com/>
        PREFIX ocel: <https://stl.mie.utoronto.ca/ontologies/ocel/>
        SELECT (COUNT(DISTINCT ?obj) as ?count) WHERE {
            ?obj a ocel:Object .
        }
        '''
        try:
            result = self.query_sparql(obj_query)
            count = result.iloc[0, 0] if not result.empty else 0
            self._log(f"   Found {count} Object instances")
        except Exception as e:
            self._log(f"   Error querying Objects: {e}")
        
        self._log("\n4. Checking for involves relationships...")
        involves_query = '''
        PREFIX ex: <http://www.example.com/>
        PREFIX ocel: <https://stl.mie.utoronto.ca/ontologies/ocel/>
        SELECT (COUNT(*) as ?count) WHERE {
            ?event ocel:involves ?obj .
        }
        '''
        try:
            result = self.query_sparql(involves_query)
            count = result.iloc[0, 0] if not result.empty else 0
            self._log(f"   Found {count} involves relationships")
        except Exception as e:
            self._log(f"   Error querying involves: {e}")
        
        self._log("\n5. Sample RDF predicates...")
        pred_query = '''
        SELECT DISTINCT ?p (COUNT(*) as ?count) WHERE {
            ?s ?p ?o .
        } GROUP BY ?p LIMIT 10
        '''
        try:
            result = self.query_sparql(pred_query)
            if not result.empty:
                self._log("   Predicates found:")
                for idx, row in result.iterrows():
                    self._log(f"      {row.iloc[0]}: {row.iloc[1]} triples")
            else:
                self._log("   No predicates found")
        except Exception as e:
            self._log(f"   Error listing predicates: {e}")
        
        self._log("\n6. Checking staging files...")
        self._log(f"   OBDA file: {self.obda_mapping_file}")
        self._log(f"   Exists: {self.obda_mapping_file.exists()}")
        if self.obda_mapping_file.exists():
            content = self.obda_mapping_file.read_text()
            lines = content.split('\n')
            self._log(f"   File size: {len(content)} bytes, {len(lines)} lines")
            if len(lines) > 5:
                self._log("   First few lines:")
                for line in lines[:5]:
                    self._log(f"      {line}")
        
        self._log(f"\n   Properties file: {self.properties_file}")
        self._log(f"   Exists: {self.properties_file.exists()}")
        if self.properties_file.exists():
            content = self.properties_file.read_text()
            lines = content.split('\n')
            self._log(f"   File size: {len(content)} bytes, {len(lines)} lines")


    def _execute_cardinality_queries(self, con) -> pd.DataFrame:
        """
        Execute cardinality calculation queries directly using DuckDB.
        Creates intermediate tables for access to detailed OIG relationship data.
        
        Returns an OIG DataFrame with object interactions and cardinalities.
        """
        # Connect to DuckDB database
        con = duckdb.connect(database=str(self.db_path), read_only=False)
        
        try:
            self._log("  Cardinality step 0/5: preparing OIG working table...")
            # 0. Materialize OIG working table without PK/FK constraints.
            o2o_cols = con.execute("PRAGMA table_info('log_o2o')").fetchall()
            o2o_type_map = {col_name: col_type for _, col_name, col_type, *_ in o2o_cols}

            oid1_type = o2o_type_map.get('oid1', 'VARCHAR')
            otype1_type = o2o_type_map.get('otype1', 'VARCHAR')
            oid2_type = o2o_type_map.get('oid2', 'VARCHAR')
            otype2_type = o2o_type_map.get('otype2', 'VARCHAR')
            event_id_type = o2o_type_map.get('event_id', 'VARCHAR')
            con.execute("DROP TABLE IF EXISTS o2o")
            con.execute('''
                CREATE TABLE o2o (
                    oid1 {} NOT NULL,
                    otype1 {} NOT NULL,
                    oid2 {} NOT NULL,
                    otype2 {} NOT NULL,
                    event_id {} NOT NULL
                )
            '''.format(oid1_type, otype1_type, oid2_type, otype2_type, event_id_type))
            con.execute('''
                INSERT INTO o2o
                SELECT DISTINCT oid1, otype1, oid2, otype2, event_id
                FROM log_o2o
                WHERE oid1 IS NOT NULL
                  AND otype1 IS NOT NULL
                  AND oid2 IS NOT NULL
                  AND otype2 IS NOT NULL
                  AND event_id IS NOT NULL
            ''')
            self._log(f"    OIG interaction rows: {con.execute('SELECT COUNT(*) FROM o2o').fetchone()[0]}")

            # 1. Derive "Via Types"
            self._log("  Cardinality step 1/5: deriving typed OIG links...")
            con.execute('''
                CREATE OR REPLACE TABLE derived_o2o_typed AS
                SELECT 
                    links.oid1,
                    e1.object_type AS type1,
                    links.oid2,
                    e2.object_type AS type2,
                    links.event_id AS eid,
                    ev.activity AS via_event_type
                FROM o2o links
                JOIN log_e2o e1 ON links.oid1 = e1.object_id AND links.event_id = e1.eid
                JOIN log_e2o e2 ON links.oid2 = e2.object_id AND links.event_id = e2.eid
                JOIN log_events ev ON links.event_id = ev.eid
            ''')
            
            # 2. Get Distinct Event Types
            self._log("  Cardinality step 2/5: deriving distinct type/event combinations...")
            con.execute('''
                CREATE OR REPLACE TABLE derived_o2o_typed_distinct AS
                SELECT DISTINCT
                    type1,
                    type2,
                    via_event_type
                FROM derived_o2o_typed
            ''')
            
            # 3. Calculate Cardinalities
            self._log("  Cardinality step 3/5: calculating min/max cardinalities...")
            con.execute('''
                CREATE OR REPLACE TABLE derived_o2o_etype_cardinalities AS
                WITH 
                actual_counts AS (
                    SELECT 
                        type1, type2, via_event_type, oid1, COUNT(DISTINCT oid2) as num_connected
                    FROM derived_o2o_typed
                    GROUP BY type1, type2, via_event_type, oid1
                ),
                relevant_objects AS (
                    SELECT DISTINCT 
                        t.type1, 
                        t.type2, 
                        t.via_event_type, 
                        link.object_id as oid1
                    FROM derived_o2o_typed_distinct t
                    JOIN log_events ev ON t.via_event_type = ev.activity
                    JOIN log_e2o link ON ev.eid = link.eid
                    WHERE link.object_type = t.type1
                ),
                object_stats AS (
                    SELECT 
                        base.type1,
                        base.type2,
                        base.via_event_type,
                        COALESCE(curr.num_connected, 0) as connection_count
                    FROM relevant_objects base
                    LEFT JOIN actual_counts curr 
                        ON base.type1 = curr.type1 
                        AND base.type2 = curr.type2 
                        AND base.via_event_type = curr.via_event_type
                        AND base.oid1 = curr.oid1
                )
                SELECT 
                    type1, 
                    type2,
                    via_event_type,
                    MIN(connection_count) AS min_card,
                    MAX(connection_count) AS max_card
                FROM object_stats
                GROUP BY type1, type2, via_event_type
            ''')
            
            # 4. Final AOG Aggregation (Updated with Global Populations)
            self._log("  Cardinality step 4/5: building final AOG table...")
            con.execute('''
                CREATE OR REPLACE TABLE o2o_etype_schema AS
                WITH event_specific_populations AS (
                    SELECT 
                        ev.activity AS event_type,
                        link.object_type,
                        COUNT(DISTINCT link.object_id) as event_pop
                    FROM log_events ev
                    JOIN log_e2o link ON ev.eid = link.eid
                    GROUP BY ev.activity, link.object_type
                ),
                global_populations AS (
                    SELECT object_type, COUNT(DISTINCT object_id) as total_pop
                    FROM log_e2o
                    GROUP BY object_type
                ),
                earliest_event_populations AS (
                    SELECT
                        obj.object_type,
                        ev.activity AS event_type,
                        COUNT(DISTINCT obj.object_id) AS earliest_pop
                    FROM objects obj
                    JOIN log_events ev ON obj.earliest_event_id = ev.eid
                    GROUP BY obj.object_type, ev.activity
                ),
                latest_event_populations AS (
                    SELECT
                        obj.object_type,
                        ev.activity AS event_type,
                        COUNT(DISTINCT obj.object_id) AS latest_pop
                    FROM objects obj
                    JOIN log_events ev ON obj.latest_event_id = ev.eid
                    GROUP BY obj.object_type, ev.activity
                )
                SELECT 
                    r.type1 AS otype1,
                    p1.event_pop AS otype1_part_pop,
                    gp1.total_pop AS otype1_total_pop,
                    COALESCE(ep1.earliest_pop, 0) AS otype1_earliest_pop,
                    COALESCE(lp1.latest_pop, 0) AS otype1_latest_pop,
                    r.type2 AS otype2,
                    p2.event_pop AS otype2_part_pop,
                    gp2.total_pop AS otype2_total_pop,
                    COALESCE(ep2.earliest_pop, 0) AS otype2_earliest_pop,
                    COALESCE(lp2.latest_pop, 0) AS otype2_latest_pop,
                    r.via_event_type AS viatype,
                    c_forward.min_card AS ABCardinalityMin,
                    c_forward.max_card AS ABCardinalityMax,
                    c_reverse.min_card AS BACardinalityMin,
                    c_reverse.max_card AS BACardinalityMax
                FROM derived_o2o_typed_distinct r
                JOIN derived_o2o_etype_cardinalities c_forward 
                    ON r.type1 = c_forward.type1 
                    AND r.type2 = c_forward.type2 
                    AND r.via_event_type = c_forward.via_event_type
                JOIN derived_o2o_etype_cardinalities c_reverse 
                    ON r.type1 = c_reverse.type2 
                    AND r.type2 = c_reverse.type1 
                    AND r.via_event_type = c_reverse.via_event_type
                JOIN event_specific_populations p1 
                    ON r.type1 = p1.object_type 
                    AND r.via_event_type = p1.event_type
                JOIN event_specific_populations p2 
                    ON r.type2 = p2.object_type 
                    AND r.via_event_type = p2.event_type
                JOIN global_populations gp1 
                    ON r.type1 = gp1.object_type
                JOIN global_populations gp2 
                    ON r.type2 = gp2.object_type
                LEFT JOIN earliest_event_populations ep1
                    ON r.type1 = ep1.object_type
                    AND r.via_event_type = ep1.event_type
                LEFT JOIN latest_event_populations lp1
                    ON r.type1 = lp1.object_type
                    AND r.via_event_type = lp1.event_type
                LEFT JOIN earliest_event_populations ep2
                    ON r.type2 = ep2.object_type
                    AND r.via_event_type = ep2.event_type
                LEFT JOIN latest_event_populations lp2
                    ON r.type2 = lp2.object_type
                    AND r.via_event_type = lp2.event_type
                WHERE r.type1 <= r.type2 
            ''')

            # 5. Materialize role rows for simple OBDA mapping queries
            self._log("  Cardinality step 5/5: materializing role statistics...")
            con.execute('''
                CREATE OR REPLACE TABLE o2o_event_object_roles AS
                WITH role_pairs AS (
                    SELECT DISTINCT
                        ev.activity AS activity,
                        link.object_type AS otype
                    FROM log_events ev
                    JOIN log_e2o link ON ev.eid = link.eid
                ),
                global_populations AS (
                    SELECT
                        object_type AS otype,
                        COUNT(DISTINCT object_id) AS total_pop
                    FROM objects
                    GROUP BY object_type
                ),
                role_participation_populations AS (
                    SELECT
                        ev.activity AS activity,
                        link.object_type AS otype,
                        COUNT(DISTINCT link.object_id) AS part_pop
                    FROM log_events ev
                    JOIN log_e2o link ON ev.eid = link.eid
                    GROUP BY ev.activity, link.object_type
                ),
                earliest_event_populations AS (
                    SELECT
                        ev.activity AS activity,
                        obj.object_type AS otype,
                        COUNT(DISTINCT obj.object_id) AS earliest_pop
                    FROM objects obj
                    JOIN log_events ev ON obj.earliest_event_id = ev.eid
                    GROUP BY ev.activity, obj.object_type
                ),
                latest_event_populations AS (
                    SELECT
                        ev.activity AS activity,
                        obj.object_type AS otype,
                        COUNT(DISTINCT obj.object_id) AS latest_pop
                    FROM objects obj
                    JOIN log_events ev ON obj.latest_event_id = ev.eid
                    GROUP BY ev.activity, obj.object_type
                ),
                object_role_counts AS (
                    SELECT
                        ev.activity AS activity,
                        link.object_type AS otype,
                        link.object_id,
                        COUNT(DISTINCT link.eid) AS role_count
                    FROM log_events ev
                    JOIN log_e2o link ON ev.eid = link.eid
                    GROUP BY ev.activity, link.object_type, link.object_id
                ),
                object_role_cardinalities AS (
                    SELECT
                        rp.activity,
                        rp.otype,
                        MIN(COALESCE(orc.role_count, 0)) AS object_role_min_card,
                        MAX(COALESCE(orc.role_count, 0)) AS object_role_max_card
                    FROM role_pairs rp
                    JOIN objects obj ON obj.object_type = rp.otype
                    LEFT JOIN object_role_counts orc
                        ON orc.activity = rp.activity
                        AND orc.otype = rp.otype
                        AND orc.object_id = obj.object_id
                    GROUP BY rp.activity, rp.otype
                ),
                event_role_counts AS (
                    SELECT
                        ev.activity AS activity,
                        link.object_type AS otype,
                        link.eid,
                        COUNT(DISTINCT link.object_id) AS object_count
                    FROM log_events ev
                    JOIN log_e2o link ON ev.eid = link.eid
                    GROUP BY ev.activity, link.object_type, link.eid
                ),
                event_role_cardinalities AS (
                    SELECT
                        rp.activity,
                        rp.otype,
                        MIN(COALESCE(erc.object_count, 0)) AS event_role_min_card,
                        MAX(COALESCE(erc.object_count, 0)) AS event_role_max_card
                    FROM role_pairs rp
                    JOIN log_events ev ON ev.activity = rp.activity
                    LEFT JOIN event_role_counts erc
                        ON erc.activity = rp.activity
                        AND erc.otype = rp.otype
                        AND erc.eid = ev.eid
                    GROUP BY rp.activity, rp.otype
                )
                SELECT
                    rp.activity,
                    rp.otype,
                    COALESCE(pp.part_pop, 0) AS part_pop,
                    COALESCE(gp.total_pop, 0) AS total_pop,
                    COALESCE(ep.earliest_pop, 0) AS earliest_pop,
                    COALESCE(lp.latest_pop, 0) AS latest_pop,
                    COALESCE(orc.object_role_min_card, 0) AS object_role_min_card,
                    COALESCE(orc.object_role_max_card, 0) AS object_role_max_card,
                    COALESCE(erc.event_role_min_card, 0) AS event_role_min_card,
                    COALESCE(erc.event_role_max_card, 0) AS event_role_max_card,
                    COALESCE(orc.object_role_min_card, 0) AS min_card,
                    COALESCE(orc.object_role_max_card, 0) AS max_card
                FROM role_pairs rp
                LEFT JOIN role_participation_populations pp
                    ON pp.activity = rp.activity
                    AND pp.otype = rp.otype
                LEFT JOIN global_populations gp
                    ON gp.otype = rp.otype
                LEFT JOIN earliest_event_populations ep
                    ON ep.activity = rp.activity
                    AND ep.otype = rp.otype
                LEFT JOIN latest_event_populations lp
                    ON lp.activity = rp.activity
                    AND lp.otype = rp.otype
                LEFT JOIN object_role_cardinalities orc
                    ON orc.activity = rp.activity
                    AND orc.otype = rp.otype
                LEFT JOIN event_role_cardinalities erc
                    ON erc.activity = rp.activity
                    AND erc.otype = rp.otype
            ''')
            
            # Retrieve Result
            self._log("  Retrieving final cardinality dataframe...")
            df_result = con.execute("SELECT * FROM o2o_etype_schema ORDER BY otype1, otype2, viatype").fetch_df()
            
            return df_result
        finally:
            con.close()


    def visualize_object_interaction_graph(self, schema_df: pd.DataFrame, output_file: str = "object_interaction_graph.html"):
        """Delegate OIG visualization to the dedicated visualizer class."""
        self.visualizer.visualize_object_interaction_graph(schema_df, output_file)

    def visualize_schema(self, schema_df: pd.DataFrame, output_file: str = "schema_graph.html"):
        """Backward-compatible alias for visualize_object_interaction_graph()."""
        self.visualizer.visualize_schema(schema_df, output_file)

    def _get_event_object_population_stats(self) -> pd.DataFrame:
        """
        Build reified EventObjectRole statistics directly from DuckDB.

        Returns:
            pd.DataFrame with columns:
                - activity
                - otype
                - part_pop
                - total_pop
                - earliest_pop
                - latest_pop
                - object_role_min_card
                - object_role_max_card
                - event_role_min_card
                - event_role_max_card
                - min_card (backward-compatible alias of object_role_min_card)
                - max_card (backward-compatible alias of object_role_max_card)
        """
        con = duckdb.connect(database=str(self.db_path), read_only=False)
        try:
            return con.execute('''
                SELECT
                    activity,
                    otype,
                    part_pop,
                    total_pop,
                    earliest_pop,
                    latest_pop,
                    object_role_min_card,
                    object_role_max_card,
                    event_role_min_card,
                    event_role_max_card,
                    min_card,
                    max_card
                FROM o2o_event_object_roles
                ORDER BY activity, otype
            ''').fetch_df()
        finally:
            con.close()

    def visualize_object_role_ontology_graph(self, output_file: str = "object_role_ontology_graph.html"):
        """Delegate ORO graph visualization to the dedicated visualizer class."""
        stats_df = self._get_event_object_population_stats()
        self.visualizer.visualize_object_role_ontology_graph(stats_df, output_file)

    def visualize_event_object_schema(self, output_file: str = "event_object_schema_graph.html"):
        """Backward-compatible alias for visualize_object_role_ontology_graph()."""
        self.visualizer.visualize_event_object_schema(stats_df=self._get_event_object_population_stats(), output_file=output_file)

    def _load_and_transform(self):
        """Reads JSON, cleans columns, handles resources, and melts E2O data."""
        
        self._log("Loading OCEL JSON...")
        ocel_data = pm4py.read_ocel2_json(str(self.input_path))
        raw_df = ocel_data.get_extended_table()
        
        # Handle 'resource' column if present (P2P logic)
        if 'resource' in raw_df.columns:
            self._log("Detected 'resource' column, converting to object type...")
            raw_df['type:resource'] = raw_df['resource'].apply(lambda x: [x] if pd.notna(x) else [])
            raw_df = raw_df.drop(columns=['resource'])

        # Clean column names
        raw_df.columns = [(x.replace(' ', '_').replace('ocel:', '')).lower() for x in list(raw_df.columns)]
        
        # Filter columns
        object_columns = [x for x in list(raw_df.columns) if x.startswith('type:')]
        event_columns = set(raw_df.columns) - set(object_columns)
        
        # Create Event DataFrame
        event_df = raw_df[list(event_columns)].copy()
        
        # Create E2O DataFrame
        e2o_df = raw_df[['eid'] + object_columns].copy()
        e2o_df = e2o_df.melt(
            id_vars=['eid'], 
            value_vars=object_columns, 
            var_name='object_type', 
            value_name='object_id'
        )
        e2o_df = e2o_df.explode('object_id')
        e2o_df = e2o_df.dropna(subset=['object_id'])
        e2o_df['object_type'] = (
            e2o_df['object_type']
            .str.replace('type:', '')
            .str.replace(' ', '_')
        )
        
        # Store unique object types for DB creation
        self.object_types = [col.replace('type:', '').replace(' ', '_') for col in object_columns]
        
        return event_df, e2o_df

    def _init_db_tables(self, con, events_df: pd.DataFrame, e2o_df: pd.DataFrame):
        """Creates initial tables in DuckDB from pandas DataFrames."""
        # Register incoming dataframes and stage them in temporary tables for type introspection.
        self._log("  Registering DataFrames...")
        con.register('events_df', events_df)
        con.register('e2o_df', e2o_df)
        con.execute("CREATE TEMP TABLE _events_raw AS SELECT * FROM events_df")
        con.execute("CREATE TEMP TABLE _e2o_raw AS SELECT * FROM e2o_df")

        # Build log_events with an explicit primary key.
        self._log("  Creating log_events table...")
        events_cols = con.execute("PRAGMA table_info('_events_raw')").fetchall()
        event_defs = []
        for _, col_name, col_type, *_ in events_cols:
            not_null = " NOT NULL" if col_name == 'eid' else ""
            event_defs.append(f'"{col_name}" {col_type}{not_null}')

        con.execute("DROP TABLE IF EXISTS log_events")
        con.execute(f'''
            CREATE TABLE log_events (
                {', '.join(event_defs)},
                PRIMARY KEY (eid)
            )
        ''')
        con.execute('''
            INSERT INTO log_events
            SELECT DISTINCT *
            FROM _events_raw
            WHERE eid IS NOT NULL
        ''')
        self._log(f"    Created log_events with {con.execute('SELECT COUNT(*) FROM log_events').fetchone()[0]} rows")

        # Inspect E2O staging schema for type-safe table definitions.
        self._log("  Creating log_e2o table...")
        e2o_cols = con.execute("PRAGMA table_info('_e2o_raw')").fetchall()
        e2o_defs = []
        for _, col_name, col_type, *_ in e2o_cols:
            not_null = " NOT NULL" if col_name in {'eid', 'object_id', 'object_type'} else ""
            e2o_defs.append(f'"{col_name}" {col_type}{not_null}')

        # Build canonical objects table with object_id as primary key.
        object_id_type = next((col_type for _, col_name, col_type, *_ in e2o_cols if col_name == 'object_id'), 'VARCHAR')
        object_type_type = next((col_type for _, col_name, col_type, *_ in e2o_cols if col_name == 'object_type'), 'VARCHAR')
        
        # Get event_id type from events
        event_id_type = next((col_type for _, col_name, col_type, *_ in events_cols if col_name == 'eid'), 'VARCHAR')
        
        self._log("  Creating objects table (this may take a moment for large datasets)...")
        con.execute("DROP TABLE IF EXISTS objects")
        con.execute('''
            CREATE TABLE objects (
                object_id {} NOT NULL,
                object_type {} NOT NULL,
                earliest_event_id {},
                latest_event_id {},
                PRIMARY KEY (object_id),
                FOREIGN KEY (earliest_event_id) REFERENCES log_events(eid),
                FOREIGN KEY (latest_event_id) REFERENCES log_events(eid)
            )
        '''.format(object_id_type, object_type_type, event_id_type, event_id_type))
        
        # Optimized insert: compute event boundaries more efficiently
        self._log("    Computing earliest/latest events per object...")
        con.execute('''
            INSERT INTO objects
            SELECT 
                base.object_id,
                base.object_type,
                early.eid as earliest_event_id,
                late.eid as latest_event_id
            FROM (
                SELECT
                    object_id,
                    object_type,
                    ROW_NUMBER() OVER (PARTITION BY object_id ORDER BY object_type) AS rn
                FROM _e2o_raw
                WHERE object_id IS NOT NULL
                  AND object_type IS NOT NULL
            ) base
            LEFT JOIN (
                SELECT 
                    e2o.object_id,
                    e2o.eid,
                    ev.timestamp,
                    ROW_NUMBER() OVER (PARTITION BY e2o.object_id ORDER BY ev.timestamp ASC, e2o.eid ASC) as rn
                FROM _e2o_raw e2o
                LEFT JOIN _events_raw ev ON e2o.eid = ev.eid
            ) early ON base.object_id = early.object_id AND early.rn = 1
            LEFT JOIN (
                SELECT 
                    e2o.object_id,
                    e2o.eid,
                    ev.timestamp,
                    ROW_NUMBER() OVER (PARTITION BY e2o.object_id ORDER BY ev.timestamp DESC, e2o.eid DESC) as rn
                FROM _e2o_raw e2o
                LEFT JOIN _events_raw ev ON e2o.eid = ev.eid
            ) late ON base.object_id = late.object_id AND late.rn = 1
            WHERE base.rn = 1
        ''')
        self._log(f"    Created objects table with {con.execute('SELECT COUNT(*) FROM objects').fetchone()[0]} rows")

        # Build log_e2o without PK/FK constraints to avoid DuckDB instability on bulk insert.
        self._log("  Creating log_e2o table...")
        con.execute("DROP TABLE IF EXISTS log_e2o")
        con.execute(f'''
            CREATE TABLE log_e2o (
                {', '.join(e2o_defs)}
            )
        ''')
        con.execute('''
            INSERT INTO log_e2o
            SELECT DISTINCT *
            FROM _e2o_raw
            WHERE object_id IS NOT NULL
              AND eid IS NOT NULL
              AND object_type IS NOT NULL
        ''')
        con.execute('''
            DELETE FROM log_e2o
            WHERE object_id NOT IN (SELECT object_id FROM objects)
        ''')
        self._log(f"    Created log_e2o with {con.execute('SELECT COUNT(*) FROM log_e2o').fetchone()[0]} rows")
        
        # Create Object Tables
        self._log("  Creating per-type object tables...")
        for otype in self.object_types:
            con.execute(f"DROP TABLE IF EXISTS obj_{otype}")
            con.execute(f'''
                CREATE TABLE obj_{otype} (
                    object_id {object_id_type} NOT NULL,
                    earliest_event_id {event_id_type},
                    latest_event_id {event_id_type},
                    PRIMARY KEY (object_id),
                    FOREIGN KEY (earliest_event_id) REFERENCES log_events(eid),
                    FOREIGN KEY (latest_event_id) REFERENCES log_events(eid)
                )
            ''')
            con.execute(f'''
                INSERT INTO obj_{otype}
                SELECT 
                    object_id,
                    earliest_event_id,
                    latest_event_id
                FROM objects
                WHERE object_type = '{otype}'
            ''')
        
        # Derive O2O relationships
        self._derive_o2o_relationships(con)
        self._derive_o2o_activity(con)

    def _verify_duckdb_tables(self, con):
        """Verify that DuckDB tables have been created and contain data."""
        self._log("\n  Verifying DuckDB tables...")
        
        try:
            # Check log_events
            result = con.execute("SELECT COUNT(*) as count FROM log_events").fetchall()
            event_count = result[0][0] if result else 0
            self._log(f"    log_events: {event_count} rows")
            
            # Check log_e2o
            result = con.execute("SELECT COUNT(*) as count FROM log_e2o").fetchall()
            e2o_count = result[0][0] if result else 0
            self._log(f"    log_e2o: {e2o_count} rows")
            
            # Check log_o2o (OIG interactions)
            result = con.execute("SELECT COUNT(*) as count FROM log_o2o").fetchall()
            o2o_count = result[0][0] if result else 0
            self._log(f"    log_o2o (OIG interactions): {o2o_count} rows")
            
            # Check log_o2o_detailed (OIG interactions with event context)
            result = con.execute("SELECT COUNT(*) as count FROM log_o2o_detailed").fetchall()
            o2o_detailed_count = result[0][0] if result else 0
            self._log(f"    log_o2o_detailed (OIG + event context): {o2o_detailed_count} rows")
            
            # Check unique activities
            result = con.execute("SELECT COUNT(DISTINCT activity) as count FROM log_events").fetchall()
            activity_count = result[0][0] if result else 0
            self._log(f"    Unique activities: {activity_count}")
            
            # Check unique object types
            result = con.execute("SELECT COUNT(DISTINCT object_type) as count FROM log_e2o").fetchall()
            otype_count = result[0][0] if result else 0
            self._log(f"    Unique object types: {otype_count}")
            
            if event_count == 0 or e2o_count == 0:
                self._log("    ⚠ WARNING: Tables appear to be empty!")
                
        except Exception as e:
            self._log(f"    ✗ Error verifying tables: {e}")

    def _derive_o2o_relationships(self, con):
        """Derives OIG object interactions by joining E2O on Event ID."""
        self._log("  Deriving OIG object interactions...")
        e2o_cols = con.execute("PRAGMA table_info('log_e2o')").fetchall()
        e2o_type_map = {col_name: col_type for _, col_name, col_type, *_ in e2o_cols}
        object_id_type = e2o_type_map.get('object_id', 'VARCHAR')
        object_type_type = e2o_type_map.get('object_type', 'VARCHAR')
        eid_type = e2o_type_map.get('eid', 'VARCHAR')

        con.execute("DROP TABLE IF EXISTS log_o2o")
        con.execute('''
            CREATE TABLE log_o2o (
                oid1 {} NOT NULL,
                otype1 {} NOT NULL,
                oid2 {} NOT NULL,
                otype2 {} NOT NULL,
                event_id {} NOT NULL
            )
        '''.format(object_id_type, object_type_type, object_id_type, object_type_type, eid_type))
        con.execute('''
            INSERT INTO log_o2o
            SELECT DISTINCT
                e2o1.object_id AS oid1,
                e2o1.object_type AS otype1,
                e2o2.object_id AS oid2,
                e2o2.object_type AS otype2,
                e2o1.eid AS event_id
            FROM log_e2o e2o1
            JOIN log_e2o e2o2
                ON e2o1.eid = e2o2.eid
                AND e2o1.object_id <> e2o2.object_id
        ''')
        self._log(f"    Created log_o2o with {con.execute('SELECT COUNT(*) FROM log_o2o').fetchone()[0]} rows")

    def _derive_o2o_activity(self, con):
        """Attach event activity and timestamp to OIG object interactions to avoid heavy SPARQL joins."""
        self._log("  Deriving detailed OIG object interactions with activities...")
        o2o_cols = con.execute("PRAGMA table_info('log_o2o')").fetchall()
        o2o_type_map = {col_name: col_type for _, col_name, col_type, *_ in o2o_cols}
        events_cols = con.execute("PRAGMA table_info('log_events')").fetchall()
        events_type_map = {col_name: col_type for _, col_name, col_type, *_ in events_cols}

        oid1_type = o2o_type_map.get('oid1', 'VARCHAR')
        otype1_type = o2o_type_map.get('otype1', 'VARCHAR')
        oid2_type = o2o_type_map.get('oid2', 'VARCHAR')
        otype2_type = o2o_type_map.get('otype2', 'VARCHAR')
        event_id_type = o2o_type_map.get('event_id', 'VARCHAR')
        activity_type = events_type_map.get('activity', 'VARCHAR')
        timestamp_type = events_type_map.get('timestamp', 'TIMESTAMP')

        con.execute("DROP TABLE IF EXISTS log_o2o_detailed")
        con.execute('''
            CREATE TABLE log_o2o_detailed (
                oid1 {} NOT NULL,
                otype1 {} NOT NULL,
                oid2 {} NOT NULL,
                otype2 {} NOT NULL,
                event_id {} NOT NULL,
                activity {},
                timestamp {}
            )
        '''.format(oid1_type, otype1_type, oid2_type, otype2_type, event_id_type, activity_type, timestamp_type))
        con.execute('''
            INSERT INTO log_o2o_detailed
            SELECT
                o2o.oid1,
                o2o.otype1,
                o2o.oid2,
                o2o.otype2,
                o2o.event_id,
                e.activity,
                e.timestamp
            FROM log_o2o o2o
            JOIN log_events e
                ON o2o.event_id = e.eid
        ''')
        self._log(f"    Created log_o2o_detailed with {con.execute('SELECT COUNT(*) FROM log_o2o_detailed').fetchone()[0]} rows")

