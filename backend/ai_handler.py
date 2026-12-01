import traceback
from flask import Flask, app, jsonify, request
from flask_cors import CORS
from flask_jwt_extended import jwt_required, get_jwt_identity, JWTManager

from database import execute_read
from ai_chatbot import AIChatbot
from config import Config
from data_logger import DataLogger
from print_log import Logger
logger = Logger(disable=False)
# Initialize Flask app
app = Flask(__name__)
app.config.from_object(Config)
# Enable CORS
CORS(app, supports_credentials=True,origins=["http://localhost:3000"])
JWT_MANAGER = JWTManager(app)
ai_chatbot = AIChatbot(model=Config.AI_MODEL, api_key=Config.OPENAI_API_KEY)
# Validate configuration
Config.validate()


@app.route('/service/ai/chat', methods=['POST'])
@jwt_required()
def ai_chat():
    """Send message to AI chatbot with optional code and error context"""
    try:
        data = request.get_json()

        pid = data.get('pid', 'unknown_problem')
        message = data.get('message', '')
        history = data.get('history', '')
        model = data.get('model', '')
        problem_context = data.get('problem', None)
        code_context = data.get('code', None)
        error_context = data.get('error', None)
        
        uid = get_jwt_identity()

        cohort_resp = execute_read('SELECT cohort FROM user_profiles WHERE uid=:uid',{'uid':uid})[0].get('cohort')
        cohort = int(cohort_resp) if cohort_resp else 0
        if not message:
            return jsonify({"success": False, "error": "No message provided"}), 400
        
        # logger.log('[INFO]',f'user message:{message}\n\nhistory: {history}\n\n{problem_context}\n\n{code_context}')
        
        response = ai_chatbot.get_response(message, history, cohort, model, problem_context, code_context, error_context)
        datalogger = DataLogger()
        datalogger.add_message(uid=uid, pid=pid,role= 'user',content= message,code_context= code_context,error_context= error_context)
        datalogger.add_message(uid=uid,pid= pid, role='assistant', content=response)
        return jsonify({
            "success": True,
            "response": response
        })
        
    except Exception as e:
        logger.log("ERROR", f"AI chat failed: {str(e)}")
        traceback.print_exc()
        return jsonify({"success": False, "error": str(e)}), 500


@app.route('/service/ai/explain-failure', methods=['POST'])
@jwt_required()
def explain_failure():
    """Explain test case failure"""
    try:
        data = request.get_json()
        raw_error = data.get('error', '')
        explanation = ai_chatbot.simplify_error(raw_stack_trace=raw_error)
        
        return jsonify({"success": True, "explanation": explanation})
        
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@app.route('/service/ai/code/complexity', methods=['POST'])
@jwt_required()
def analyze_complexity():
    """Analyze time and space complexity of code using AI"""
    try:
        data = request.get_json()
        code = data.get('code')
        language = data.get('language', 'python')
        
        if not code:
            return jsonify({"success": False, "error": "No code provided"}), 400
        
        complexity_analysis = ai_chatbot.get_complexity(code,language)
        
        return jsonify({
            "success": True,
            "analysis": complexity_analysis
        })
        
    except Exception as e:
        logger.log("ERROR", f"Complexity analysis failed: {str(e)}")
        return jsonify({"success": False, "error": str(e)}), 500

if __name__ == '__main__':
    logger.log("INFO", f"Starting CodeIDE AI Server")
    logger.log("INFO", f"AI Model: {Config.AI_MODEL}")
    logger.log("INFO", f"Server running on {Config.HOST}:{Config.AIPORT}")
    
    app.run(host=Config.HOST, port=Config.AIPORT, debug=Config.DEBUG)