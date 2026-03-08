import os
import asyncio
import base64
from flask import Flask, request, jsonify, render_template_string
from typing import Annotated, TypedDict, Literal

# LangChain / LangGraph Imports
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_core.messages import SystemMessage, HumanMessage, ToolMessage, AIMessage
from langgraph.graph import StateGraph, START, END
from langgraph.prebuilt import ToolNode
from langgraph.graph.message import add_messages

# -------------------------------------------------------------------
# 1. Configuration & Setup
# -------------------------------------------------------------------
app = Flask(__name__)
api_key = os.environ.get("GEMINI_API_KEY")

if not api_key:
    raise ValueError("GEMINI_API_KEY is missing. Please set it in your environment.")

# Import the database tool and schema from your db_server file
from db_server import query_retail_database, SCHEMA_CONTEXT
tools = [query_retail_database] 

class AgentState(TypedDict):
    # 'add_messages' keeps a rolling history of the chat
    messages: Annotated[list, add_messages]
    retry_count: int 

# -------------------------------------------------------------------
# 2. Graph Nodes
# -------------------------------------------------------------------

def agent_node(state: AgentState):
    """
    The Brain: Dynamically generates instructions based on whether we are 
    starting, repairing a SQL error, or summarizing tool results.
    """
    base_instructions = f"You are a Retail Assistant. Date: 2023-10-27.\nSCHEMA:\n{SCHEMA_CONTEXT}"
    
    retry_count = state.get("retry_count", 0)
    last_msg = state["messages"][-1]
    
    # Check if we just got successful data from a tool
    is_tool_result = isinstance(last_msg, ToolMessage) and "SQL Error" not in last_msg.content

    if is_tool_result:
        iteration_context = "SUCCESS: The data has been retrieved. Synthesize it into a professional response."
    elif retry_count > 0:
        iteration_context = f"REPAIR: Attempt #{retry_count+1}. Fix the SQL error found in the last ToolMessage."
    else:
        iteration_context = "START: Analyze the user input (Text or Voice) and generate a DuckDB SQL query."

    full_system_msg = SystemMessage(content=base_instructions + "\n" + iteration_context)
    
    # Filter out previous system messages so the model doesn't get conflicting instructions
    filtered_messages = [msg for msg in state["messages"] if not isinstance(msg, SystemMessage)]
    
    # Initialize Gemini 2.0 Flash for Multimodal support
    llm = ChatGoogleGenerativeAI(model="gemini-2.0-flash", temperature=0, api_key=api_key)
    llm_with_tools = llm.bind_tools(tools)
    
    response = llm_with_tools.invoke([full_system_msg] + filtered_messages)
    return {"messages": [response]}

def tool_node_wrapper(state: AgentState):
    """
    Executes the SQL query and updates the retry_count if an error occurs.
    """
    processor = ToolNode(tools)
    result = processor.invoke(state)
    
    tool_messages = result["messages"]
    # We look for the "SQL Error" string we defined in the MCP server
    is_error = any("SQL Error" in msg.content for msg in tool_messages)
    
    current_retry = state.get("retry_count", 0)
    new_retry_count = current_retry + 1 if is_error else 0
    
    return {
        "messages": tool_messages,
        "retry_count": new_retry_count
    }

# -------------------------------------------------------------------
# 3. Graph Edges (Flow Logic)
# -------------------------------------------------------------------

def should_continue(state: AgentState) -> Literal["tools", END]:
    """Routes to tools if the LLM generated a tool call, otherwise stops."""
    last_message = state["messages"][-1]
    if hasattr(last_message, "tool_calls") and last_message.tool_calls:
        return "tools"
    return END

def post_tool_logic(state: AgentState) -> Literal["agent", END]:
    """Routes back to agent for repair/summary, or stops if retries exceed 3."""
    if state.get("retry_count", 0) > 3:
        return END
    return "agent"

# -------------------------------------------------------------------
# 4. Building the Graph
# -------------------------------------------------------------------
workflow = StateGraph(AgentState)

workflow.add_node("agent", agent_node)
workflow.add_node("tools", tool_node_wrapper)

workflow.add_edge(START, "agent")
workflow.add_conditional_edges("agent", should_continue)
workflow.add_conditional_edges("tools", post_tool_logic)

app_graph = workflow.compile()

# -------------------------------------------------------------------
# 5. Multimodal Execution Wrapper
# -------------------------------------------------------------------
async def run_agent_workflow(user_text=None, audio_bytes=None):
    """
    Constructs the initial HumanMessage. If audio_bytes is present, 
    it is sent as a 'media' part directly to Gemini.
    """
    content = []
    if user_text:
        content.append({"type": "text", "text": user_text})
    
    if audio_bytes:
        # Base64 encode for transmission
        encoded_audio = base64.b64encode(audio_bytes).decode('utf-8')
        content.append({
            "type": "media", 
            "mime_type": "audio/wav", 
            "data": encoded_audio
        })

    # If no text was provided (voice only), we add a small hint
    if not user_text and audio_bytes:
        content.insert(0, {"type": "text", "text": "Please process this voice command:"})

    initial_state = {
        "messages": [HumanMessage(content=content)],
        "retry_count": 0
    }
    
    final_response = ""
    try:
        async for event in app_graph.astream(initial_state, stream_mode="values"):
            last_msg = event["messages"][-1]
            # Identify the final synthesis message (AI Message with no tool calls)
            if isinstance(last_msg, AIMessage) and not last_msg.tool_calls:
                final_response = last_msg.content
        
        if not final_response:
            final_response = "I was unable to retrieve the data after multiple attempts."
            
    except Exception as e:
        final_response = f"System Error: {str(e)}"

    return final_response

# -------------------------------------------------------------------
# 6. Flask Routes
# -------------------------------------------------------------------

@app.route("/")
def index():
    return render_template_string(CHAT_TEMPLATE)

@app.route("/chat", methods=["POST"])
def chat():
    q = request.form.get("question", "")
    answer = asyncio.run(run_agent_workflow(user_text=q))
    return jsonify({"answer": answer})

@app.route("/voice-chat", methods=["POST"])
def voice_chat():
    if 'audio' not in request.files:
        return jsonify({"error": "No audio file received"}), 400
    
    audio_data = request.files['audio'].read()
    answer = asyncio.run(run_agent_workflow(audio_bytes=audio_data))
    return jsonify({"answer": answer})

# -------------------------------------------------------------------
# 7. Frontend Template
# -------------------------------------------------------------------
CHAT_TEMPLATE = """
<!DOCTYPE html>
<html>
<head>
    <title>Multimodal Retail Assistant</title>
    <style>
        body { font-family: -apple-system, sans-serif; max-width: 700px; margin: 50px auto; background: #f9f9f9; }
        .box { background: white; padding: 30px; border-radius: 15px; box-shadow: 0 4px 20px rgba(0,0,0,0.1); }
        #rec-btn { background: #4f46e5; color: white; padding: 12px 24px; border: none; border-radius: 8px; cursor: pointer; font-size: 16px; }
        #rec-btn.recording { background: #ef4444; }
        #status { margin-top: 10px; font-style: italic; color: #666; }
        #response { margin-top: 20px; padding: 15px; background: #f3f4f6; border-radius: 8px; white-space: pre-wrap; }
    </style>
</head>
<body>
    <div class="box">
        <h2>Retail Assistant</h2>
        <p>Type your question or use voice command.</p>
        
        <button id="rec-btn">🎤 Start Recording</button>
        <p id="status"></p>
        
        <div id="response">Waiting for input...</div>
    </div>

    <script>
        let chunks = [];
        let recorder;
        const btn = document.getElementById('rec-btn');
        const status = document.getElementById('status');
        const responseDiv = document.getElementById('response');

        btn.onclick = async () => {
            if (recorder && recorder.state === "recording") {
                recorder.stop();
                btn.innerText = "🎤 Start Recording";
                btn.classList.remove('recording');
                status.innerText = "Processing your request...";
            } else {
                try {
                    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
                    recorder = new MediaRecorder(stream);
                    chunks = [];
                    recorder.ondataavailable = e => chunks.push(e.data);
                    recorder.onstop = async () => {
                        const blob = new Blob(chunks, { type: 'audio/wav' });
                        const fd = new FormData();
                        fd.append('audio', blob);
                        
                        const res = await fetch('/voice-chat', { method: 'POST', body: fd });
                        const data = await res.json();
                        responseDiv.innerText = data.answer;
                        status.innerText = "Ready.";
                    };
                    recorder.start();
                    btn.innerText = "🛑 Stop & Send";
                    btn.classList.add('recording');
                    status.innerText = "Listening...";
                } catch (err) {
                    alert("Microphone access denied or not available.");
                }
            }
        };
    </script>
</body>
</html>
"""

if __name__ == "__main__":
    app.run(port=5001, debug=True)