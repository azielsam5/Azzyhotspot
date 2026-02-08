Aziel Full Final Build
======================

Quick start (local):
1. cd backend/app
2. pip install -r requirements.txt
3. copy .env.example to .env and edit keys (SECRET_KEY, Stripe keys, OpenAI optional)
4. uvicorn app.main:app --reload --port 8000
5. open frontend/*.html in browser (register -> login -> feed -> ai_chat -> dashboard)

Docker:
cd base directory (where docker-compose.yml is) and run:
docker-compose up --build
