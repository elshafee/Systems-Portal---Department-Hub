#!/bin/bash
# Start all 4 services

# Cleanup trap to prevent zombie processes
trap "echo 'Shutting down servers...'; pkill -f 'flask run'; pkill -f 'python3 app.py'; exit" INT TERM EXIT

# Each app imports its own modules (core_app/services); PYTHONPATH is just a fallback
export PYTHONPATH=$(pwd)
# Load secrets (DB URLs, keys) from .env.secrets — see .env.secrets.example
if [ ! -f .env.secrets ]; then
  echo "Missing .env.secrets — copy .env.secrets.example and fill it in." >&2
  exit 1
fi
set -a
source ./.env.secrets
set +a

echo "Starting Gateway..."
cd Gateway
python3 app.py &
cd ..

echo "Starting Essic..."
cd core_app
export FLASK_RUN_PORT=5001
export SYSTEM_ORG_NAME="مدير مركز الخدمات الإلكترونية"
export SYSTEM_ORG_EXAMPLE="كلية الهندسة"
export SYSTEM_MANAGER_SIG="مدير مركز الخدمات الإلكترونية"
export SYSTEM_MANAGER_NAME="محمد كمال عبد السلام"
export SYSTEM_OFFICE_CODE="ESSIC"
export SYSTEM_TEMPLATE_FILENAME="template_essic.docx"
export SYSTEM_PREVIEW_BG="assets/doc_image3.png"
export SYSTEM_PREVIEW_FOOTER="assets/image4.png"
export SYSTEM_PREVIEW_PT="18%"
export SYSTEM_KNOWN_ABBRS="ESSIC,HUE,IT,HR"
export SYSTEM_ONEDRIVE_FOLDER="/personal/aelshafee_horus_edu_eg/Documents/ESSIC_Docs"
export SUPABASE_DB_URL="$SUPABASE_DB_URL_ESSIC"
python3 -m flask run --port=5001 &
cd ..
unset SYSTEM_MANAGER_NAME  # ESSIC-only; do not leak into the other offices

echo "Starting Faculty of Engineering..."
cd core_app
export FLASK_RUN_PORT=5002
export SYSTEM_ORG_NAME="وكيل كلية الهندسة"
export SYSTEM_ORG_EXAMPLE="وكيل كلية الهندسة"
export SYSTEM_MANAGER_SIG="وكيل كلية الهندسة"
export SYSTEM_OFFICE_CODE="CSED"
export SYSTEM_TEMPLATE_FILENAME="template_vice_dean.docx"
export SYSTEM_PREVIEW_BG="assets/vice_dean_bg.png"
export SYSTEM_PREVIEW_FOOTER="assets/blank.png"
export SYSTEM_PREVIEW_PT="22%"
export SYSTEM_KNOWN_ABBRS="Faculty of Engineering Vice Dean,HUE,IT,HR"
export SYSTEM_ONEDRIVE_FOLDER="/personal/aelshafee_horus_edu_eg/Documents/Faculty_of_Engineering_Docs"
export SUPABASE_DB_URL="$SUPABASE_DB_URL_VICE_DEAN"
python3 -m flask run --port=5002 &
cd ..

echo "Starting Artificial Engineering Department (AIE)..."
cd core_app
export FLASK_RUN_PORT=5003
export SYSTEM_ORG_NAME="رئيس قسم هندسة الذكاء الاصطناعي"
export SYSTEM_ORG_EXAMPLE="كلية الهندسة"
export SYSTEM_MANAGER_SIG="رئيس قسم هندسة الذكاء الاصطناعي"
export SYSTEM_OFFICE_CODE="AIE"
export SYSTEM_TEMPLATE_FILENAME="template_aie.docx"
export SYSTEM_PREVIEW_BG="assets/aie_bg.png"
export SYSTEM_PREVIEW_FOOTER="assets/blank.png"
export SYSTEM_PREVIEW_PT="28%"
export SYSTEM_KNOWN_ABBRS="ESSIC,HUE,IT,HR"
export SYSTEM_ONEDRIVE_FOLDER="/personal/aelshafee_horus_edu_eg/Documents/AIE_Docs"
export SUPABASE_DB_URL="$SUPABASE_DB_URL_AIE"
python3 -m flask run --port=5003 &
cd ..

echo "All systems started! Gateway is running on http://127.0.0.1:5000"
echo "Press Ctrl+C to stop all."
wait
