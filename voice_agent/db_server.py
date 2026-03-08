import duckdb
from mcp.server.fastmcp import FastMCP

# Initialize the MCP Server
mcp = FastMCP("Retail_Inventory_DB")

# -------------------------------------------------------------------
# Database Configuration (Same as before)
# -------------------------------------------------------------------
MD_DB = "md:project_882"

SCHEMA_CONTEXT = """
TABLE: v_stockout_predictions
COLUMNS: store_id, product_id, pred_date (DATE), stockout_prob (DOUBLE), predicted_flag, actual_stockout, title, price_usd, store_name, city, state
DESCRIPTION: Main risk table. High risk is stockout_prob > 0.7.

TABLE: v_replenishment_now
COLUMNS: store_id, product_id, title, available_to_promise_qty (DOUBLE)
DESCRIPTION: Items needing immediate replenishment.

TABLE: v_store_risk_summary
COLUMNS: store_id, store_name, state, avg_stockout_prob, high_risk_skus
DESCRIPTION: Aggregated risk by store.

TABLE: dim_products
COLUMNS: product_id, title, price_usd, rating
DESCRIPTION: Product metadata.

TABLE: dim_stores
COLUMNS: store_id, store_name, city, state
DESCRIPTION: Store metadata.
"""

def get_con():
    """Connects to MotherDuck or falls back to local memory."""
    try:
        con = duckdb.connect(MD_DB)
        con.execute("PRAGMA search_path = 'main'")
        return con
    except:
        return duckdb.connect()

# -------------------------------------------------------------------
# Tool Definitions (The "Skills" exposed to the Agent)
# -------------------------------------------------------------------


@mcp.tool()
def query_retail_database(sql_query: str) -> str:
    """
    Executes a read-only SQL query against the retail database.
    
    ARGS:
        sql_query: Valid DuckDB SQL.
        
    RETURNS:
        Markdown formatted table of results, or an error message.
    """
    con = get_con()
    try:
        # 1. Safety Filter (Basic)
        forbidden = ["DROP", "DELETE", "INSERT", "UPDATE", "ALTER"]
        if any(cmd in sql_query.upper() for cmd in forbidden):
            return "Error: Read-only access allowed."

        # 2. Execution
        df = con.execute(sql_query).fetchdf()
        
        if df.empty:
            return "Query executed successfully but returned 0 rows."
            
        # Limit rows to prevent blowing up the context window
        return df.head(20).to_markdown(index=False)

    except Exception as e:
        # We return the error as a string so the Agent can "see" it and fix it
        return f"SQL Error: {str(e)}"
    finally:
        con.close()

if __name__ == "__main__":
    # This runs the server
    print("Starting Retail DB MCP Server...")
    mcp.run()