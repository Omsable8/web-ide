"""
Fixed Flask-SocketIO debug server with proper DAP flow and disconnect handling
"""
from gevent import monkey; monkey.patch_all()
import gevent
from flask import Flask, request
from flask_socketio import SocketIO, join_room
from flask_cors import CORS
from config import Config
from debug_adapter_factory import DebugSessionManager, Language
from base_debug_adapter import DebuggerState
import traceback
import requests
from execution_handler import build_stdin
from print_log import Logger
logger = Logger()
# Initialize Flask app
app = Flask(__name__)
CORS(app, resources={r"/*": {"origins": Config.CORS_ORIGINS}}, supports_credentials=True)

# Initialize SocketIO
socketio = SocketIO(app, cors_allowed_origins=Config.CORS_ORIGINS, async_mode='gevent', logger=True, engineio_logger=False)

# Global session manager
session_manager = DebugSessionManager(port_range_start=5678, port_range_end=6678)


def get_language_enum(language_str: str) -> Language:
    """Convert language string to enum"""
    language_map = {
        'python': Language.PYTHON,
        'java': Language.JAVA,
        'cpp': Language.CPP,
        'c++': Language.CPP,
    }
    return language_map.get(language_str.lower(), Language.PYTHON)


@socketio.on('connect')
def handle_connect():
    """Handle client connection"""
    sid = request.sid
    logger.log("SERVER", f"✓ Client connected: {sid}")
    join_room(sid)
    socketio.emit('connected', {'status': 'ready'}, room=sid)


@socketio.on('disconnect')
def handle_disconnect():
    """Client closed tab or lost internet"""
    sid = request.sid
    logger.log("SERVER", f"✗ Client disconnected: {sid}")
    _perform_cleanup(sid, reason="client_disconnect")


@socketio.on('start_debug')
def handle_start_debug(data):
    """
    Start a new debug session with proper DAP flow:
    1. Initialize DAP
    2. Set breakpoints
    3. Send configurationDone to start execution
    """
    sid = request.sid
    logger.log("SERVER", f"=== START DEBUG REQUEST from {sid} ===")
    
    try:
        code = data.get('code', '')
        language_str = data.get('language', 'python')
        input_data = data.get('input', '')
        breakpoints = data.get('breakpoints', [])
        user_code_line_count = len(code.split('\n'))
        user_code_first_line = code.split('\n')[0]
        if not code:
            logger.log("SERVER", "ERROR: No code provided")
            socketio.emit('debug_error', {'error': 'No code provided'}, room=sid)
            return
        
        problem_id = data.get('problem_id') # Make sure frontend sends this!

        # 1. Fetch Templates & Test Cases
        driver_code = ""
        input_data = ""
    
        try:
            # Fetch from your Flask API on Port 5000
            resp = requests.get(f"http://localhost:5000/api/problems/{problem_id}/test-cases")
            if resp.status_code == 200:
                prob_data = resp.json()
                # B. Build Stdin from Test Cases

                test_cases = prob_data.get('public_test_cases', [])
                test_params = test_cases[0].get('input_params',{})
                input_data = build_stdin([test_params[0]],language=language_str) if test_cases else ""
                
            else:
                logger.log("SERVER", f" Failed to fetch test-case for {problem_id}: {resp.status_code}")
            
            resp = requests.get(f"http://localhost:5000/api/problems/{problem_id}/template?language={language_str}")
            if resp.status_code == 200:
                prob_data = resp.json()
                # B. Get Driver Code for the specific language
                template = prob_data.get('template', {})
                driver_code = template.get('driver_code', '')
                code = driver_code.replace("---INSERT USER CODE HERE---", code)
                final_code = code.split('\n')
                bp_offset = final_code.index(user_code_first_line)
                breakpoints = [bp+bp_offset for bp in breakpoints]
            else:
                logger.log("SERVER", f" Failed to fetch template for {problem_id}: {resp.status_code}")
        
        except Exception as e:
            logger.log("SERVER", f" Error fetching problem data: {e}")
        
        driver_start_line = user_code_line_count + 2
        # Convert language
        language = get_language_enum(language_str)
        
        logger.log("SERVER", f" Language: {language_str}")
        logger.log("SERVER", f" Code length: {len(code)} chars")
        logger.log("SERVER", f" Breakpoints: {breakpoints}")
        logger.log("SERVER", f" Input data: {len(input_data)} chars")
        # Event handler for debug events
        def on_debug_event(event_type: str, event_data: dict):
            """Forward debug events to frontend"""
            try:
                logger.log("SERVER", f" Event: {event_type}")
                
                if event_type == 'output':
                    # Don't send telemetry
                    logger.log("SERVER", f" Output: {event_data.get('output', '')}")
                    if event_data.get('category') == 'telemetry':
                        return
                    
                    socketio.emit('debug_output', {
                        'output': event_data.get('output', ''),
                        'category': event_data.get('category', 'stdout')
                    }, room=sid)
                
                elif event_type == 'stopped':
                    state = event_data.get('state', {})
                    reason = event_data.get('reason', 'breakpoint')
                    line = state.get('line')
                    # --- THE TRAP ---
                    if line and line >= driver_start_line:
                        logger.log("SERVER", f" User code ended at line {line-bp_offset}. Terminating session.")
                        socketio.emit('debug_terminated', {'reason': 'program_finished'}, room=sid)
                        # Optional: Force cleanup immediately
                        _perform_cleanup(sid, reason="program_finished")
                        return
                    # ----------------
                    logger.log("SERVER", f" Stopped at line {line-bp_offset}")
                    logger.log("SERVER", f" Variables: {len(state.get('variables', []))}")
                    logger.log("SERVER", f" Stack frames: {len(state.get('stack', []))}")
                    
                    socketio.emit('debug_stopped', {
                        'reason': reason,
                        'line': state.get('line')-bp_offset,
                        'column': state.get('column'),
                        'function': state.get('function'),
                        'variables': format_variables(state.get('variables', [])),
                        'stack': state.get('stack', [])
                    }, room=sid)
                
                elif event_type == 'continued':
                    socketio.emit('debug_continued', {}, room=sid)
                
                elif event_type == 'terminated':
                    logger.log("SERVER", f" Program finished naturally")
                    _perform_cleanup(sid, reason="program_terminated")
                    
            except Exception as e:
                logger.log("SERVER", f" ERROR in event handler: {e}")
                
                traceback.print_exc()
        
        # Create debug session
        
        logger.log("SERVER", f" Creating debug session...")
        adapter = session_manager.create_session(
            session_id=sid,
            code=code,
            language=language,
            input_data=input_data,
            on_event=on_debug_event
        )
        
    
        # Start debugger in background
        def start_debugger_async():
            try:
                logger.log("SERVER", f" Starting debugger async...")
                
                # Start debugger (initializes DAP but doesn't start execution)
                if not adapter.start(timeout=10.0):
                    logger.log("SERVER", "ERROR: Debugger start failed")
                    socketio.emit('debug_error', {'error': 'Failed to start debugger'}, room=sid)
                    session_manager.stop_session(sid)
                    return
                
                logger.log("SERVER", f" Debugger started, launching with breakpoints...")
                
                # Set breakpoints and send configurationDone (THIS starts execution)
                if not adapter.launch_with_breakpoints(breakpoints):
                    logger.log("SERVER", "ERROR: Launch with breakpoints failed")
                    socketio.emit('debug_error', {'error': 'Failed to launch debugger'}, room=sid)
                    session_manager.stop_session(sid)
                    return
                
                logger.log("SERVER", f" Debugger launched successfully")
                socketio.emit('debug_started', {
                    'status': 'running',
                    'language': language_str,
                    'port': adapter.port
                }, room=sid)
                
            except Exception as e:
                logger.log("SERVER", f" ERROR in start_debugger_async: {e}")
                
                traceback.print_exc()
                socketio.emit('debug_error', {'error': str(e)}, room=sid)
        
        # Run in gevent greenthread
        gevent.spawn(start_debugger_async)
    
    except Exception as e:
        logger.log("SERVER", f" ERROR in handle_start_debug: {e}")
        session_manager.stop_session(sid)
        traceback.print_exc()
        socketio.emit('debug_error', {'error': str(e)}, room=sid)


@socketio.on('continue')
def handle_continue():
    """Continue execution"""
    sid = request.sid
    logger.log("SERVER", f"Continue request from {sid}")
    
    adapter = session_manager.get_session(sid)
    if not adapter:
        logger.log("SERVER", "ERROR: No active session")
        socketio.emit('debug_error', {'error': 'No active debug session'}, room=sid)
        return
    
    if adapter.continue_execution():
        logger.log("SERVER", "Continue successful")
    else:
        logger.log("SERVER", "ERROR: Continue failed")
        socketio.emit('debug_error', {'error': 'Failed to continue'}, room=sid)


@socketio.on('step_over')
def handle_step_over():
    """Step over"""
    sid = request.sid
    logger.log("SERVER", f"Step over request from {sid}")
    
    adapter = session_manager.get_session(sid)
    if not adapter:
        socketio.emit('debug_error', {'error': 'No active debug session'}, room=sid)
        return
    
    if adapter.step_over():
        logger.log("SERVER", "Step over successful")
    else:
        logger.log("SERVER", "ERROR: Step over failed")


@socketio.on('step_into')
def handle_step_into():
    """Step into"""
    sid = request.sid
    logger.log("SERVER", f"Step into request from {sid}")
    
    adapter = session_manager.get_session(sid)
    if not adapter:
        socketio.emit('debug_error', {'error': 'No active debug session'}, room=sid)
        return
    
    adapter.step_into()


@socketio.on('step_out')
def handle_step_out():
    """Step out"""
    sid = request.sid
    logger.log("SERVER", f"Step out request from {sid}")
    
    adapter = session_manager.get_session(sid)
    if not adapter:
        socketio.emit('debug_error', {'error': 'No active debug session'}, room=sid)
        return
    
    adapter.step_out()


@socketio.on('set_breakpoints')
def handle_set_breakpoints(data):
    """Update breakpoints dynamically"""
    sid = request.sid
    logger.log("SERVER", f"Set breakpoints request from {sid}")
    
    adapter = session_manager.get_session(sid)
    if not adapter:
        socketio.emit('debug_error', {'error': 'No active debug session'}, room=sid)
        return
    
    breakpoints = data.get('breakpoints', [])
    logger.log("SERVER", f" New breakpoints: {breakpoints}")
    
    if adapter.set_breakpoints(breakpoints):
        socketio.emit('breakpoints_updated', {'breakpoints': breakpoints}, room=sid)
    else:
        socketio.emit('debug_error', {'error': 'Failed to set breakpoints'}, room=sid)


@socketio.on('evaluate')
def handle_evaluate(data):
    """Evaluate expression"""
    sid = request.sid
    adapter = session_manager.get_session(sid)
    
    if not adapter:
        socketio.emit('debug_error', {'error': 'No active debug session'}, room=sid)
        return
    
    if adapter.state != DebuggerState.PAUSED:
        socketio.emit('debug_error', {'error': 'Can only evaluate when paused'}, room=sid)
        return
    
    expression = data.get('expression', '')
    logger.log("SERVER", f" Evaluate: {expression}")
    
    if not expression:
        socketio.emit('debug_error', {'error': 'No expression provided'}, room=sid)
        return
    
    result = adapter.evaluate(expression)
    socketio.emit('evaluation_result', {
        'expression': expression,
        'result': result
    }, room=sid)


@socketio.on('get_variables')
def handle_get_variables():
    """Get current variables"""
    sid = request.sid
    adapter = session_manager.get_session(sid)
    
    if not adapter:
        socketio.emit('debug_error', {'error': 'No active debug session'}, room=sid)
        return
    
    if adapter.state != DebuggerState.PAUSED:
        socketio.emit('debug_error', {'error': 'Can only get variables when paused'}, room=sid)
        return
    
    variables = adapter.get_variables()
    socketio.emit('variables_update', {
        'variables': format_variables(variables)
    }, room=sid)


@socketio.on('get_stack_trace')
def handle_get_stack_trace():
    """Get current stack trace"""
    sid = request.sid
    adapter = session_manager.get_session(sid)
    
    if not adapter:
        socketio.emit('debug_error', {'error': 'No active debug session'}, room=sid)
        return
    
    if adapter.state != DebuggerState.PAUSED:
        socketio.emit('debug_error', {'error': 'Can only get stack when paused'}, room=sid)
        return
    
    stack = adapter.get_stack_trace()
    socketio.emit('stack_trace_update', {'stack': stack}, room=sid)


@socketio.on('stop_debug')
def handle_stop_debug():
    """User clicked 'Stop' button"""
    sid = request.sid
    logger.log("SERVER", f"Stop requested by user: {sid}")
    _perform_cleanup(sid, reason="user_stop")

def _perform_cleanup(sid, reason="unknown"):
    """
    Centralized cleanup handler.
    """
    adapter = session_manager.get_session(sid)
    
    # 1. Stop the Adapter resources
    if adapter:
        logger.log("SERVER", f" Cleaning up session {sid} (Reason: {reason})")
        session_manager.stop_session(sid) 
    else:
        logger.log("SERVER", f" Cleanup requested for {sid}, but no session found.")

    try:
        socketio.emit('debug_terminated', {'reason': reason}, room=sid)
        # socketio.emit('force_disconnect', {}, room=sid)
    except Exception as e:
        logger.log("SERVER", f" Error emitting cleanup events: {e}")

    # 3. Clean up Flask-SocketIO room (CRITICAL FIX HERE)
    try:
        socketio.server.leave_room(sid, sid, '/')
        logger.log("SERVER", f" Left room {sid}")
    except RuntimeError:
        # Fallback if we are somehow completely detached
        logger.log("SERVER", f" Could not leave room (Context Error), but session is stopped.")
    except Exception as e:
        logger.log("SERVER", f" Error leaving room: {e}")

def format_variables(variables: list) -> dict:
    result = {}
    # Strict ignore list to keep the Visualizer clean
    IGNORED_NAMES = {'self', 'cls', 'this', 'sol', 'solution'}
    
    for var in variables:
        name = var.get('name', '')
        value = var.get('value', '')
        
        # 1. Filter out internal references
        if name in IGNORED_NAMES or name.startswith('_'):
            continue
            
        # 2. Filter out function/module pointers that might leak
        if any(x in str(value) for x in ['<function', '<module', '<class']):
            continue

        result[name] = value
        
    return result

if __name__ == '__main__':
    logger.log("flask","\n" + "="*60)
    logger.log("flask","Starting Multi-Language Debug Server")
    logger.log("flask","="*60)
    logger.log("flask","Supported languages: Python, Java, C++")
    logger.log("flask","Server: http://localhost:5003")
    logger.log("flask","="*60 + "\n")
    
    try:
        socketio.run(
            app,
            host=Config.HOST,
            port=Config.DEBUGPORT,
            debug=Config.DEBUG,
            allow_unsafe_werkzeug=True,
            use_reloader=False
        )
    finally:
        logger.log("SERVER", "Shutting down...")
        session_manager.stop_all_sessions()
        logger.log("SERVER", "All sessions cleaned up")