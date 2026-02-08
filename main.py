from fastapi import FastAPI, Depends, HTTPException, Request, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel
import os, requests, stripe, paypalrestsdk, json
from .database import Base, engine, SessionLocal
from .models import User, Post, AIMessage
from .schemas import UserCreate, UserOut, Token, PostCreate, AIReq, SubscriptionReq
from .auth import get_password_hash, verify_password, create_access_token, get_current_user, oauth2_scheme
from .config import OPENAI_API_KEY, STRIPE_SECRET_KEY, STRIPE_PRICE_ID, STRIPE_WEBHOOK_SECRET, PAYPAL_CLIENT_ID, PAYPAL_CLIENT_SECRET, PAYPAL_PLAN_ID

stripe.api_key = STRIPE_SECRET_KEY

if PAYPAL_CLIENT_ID and PAYPAL_CLIENT_SECRET:
    paypalrestsdk.configure({'mode':'sandbox','client_id':PAYPAL_CLIENT_ID,'client_secret':PAYPAL_CLIENT_SECRET})

app = FastAPI(title='Aziel Full Platform')
app.add_middleware(CORSMiddleware, allow_origins=['*'], allow_methods=['*'], allow_headers=['*'])

Base.metadata.create_all(bind=engine)

@app.post('/register', response_model=UserOut)
def register(payload: UserCreate):
    db = SessionLocal()
    existing = db.query(User).filter(User.email == payload.email).first()
    if existing:
        raise HTTPException(status_code=400, detail='Email already registered')
    user = User(name=payload.name, email=payload.email, hashed_password=get_password_hash(payload.password), bio=payload.bio)
    db.add(user); db.commit(); db.refresh(user)
    return user

@app.post('/token', response_model=Token)
def login(form_data: OAuth2PasswordRequestForm = Depends()):
    db = SessionLocal()
    user = db.query(User).filter(User.email == form_data.username).first()
    if not user or not verify_password(form_data.password, user.hashed_password):
        raise HTTPException(status_code=401, detail='Incorrect username or password')
    token = create_access_token({"sub": user.email})
    return {"access_token": token, "token_type": "bearer"}

@app.get('/me', response_model=UserOut)
def read_me(current_user: User = Depends(get_current_user)):
    return current_user

@app.post('/posts')
def create_post(payload: PostCreate, current_user: User = Depends(get_current_user)):
    db = SessionLocal()
    post = Post(user_id=current_user.id, content=payload.content, image_url=payload.image_url)
    db.add(post); db.commit(); db.refresh(post)
    return {'ok': True, 'post_id': post.id}

@app.get('/feed')
def feed(current_user: User = Depends(get_current_user)):
    db = SessionLocal()
    posts = db.query(Post).order_by(Post.created_at.desc()).limit(50).all()
    result = []
    for p in posts:
        user = db.query(User).filter(User.id == p.user_id).first()
        result.append({'id': p.id, 'user': {'id': user.id, 'name': user.name}, 'content': p.content, 'image_url': p.image_url, 'created_at': str(p.created_at)})
    return {'ok': True, 'posts': result}

@app.get('/profile/{email}', response_model=UserOut)
def profile(email: str, current_user: User = Depends(get_current_user)):
    db = SessionLocal()
    user = db.query(User).filter(User.email == email).first()
    if not user:
        raise HTTPException(status_code=404, detail='User not found')
    return user

@app.post('/ai/chat')
def ai_chat(payload: AIReq, current_user: User = Depends(get_current_user)):
    db = SessionLocal()
    ai = AIMessage(user_id=current_user.id, role='user', message=payload.message)
    db.add(ai); db.commit(); db.refresh(ai)
    assistant_text = ''
    if OPENAI_API_KEY:
        try:
            resp = requests.post('https://api.openai.com/v1/chat/completions', headers={
                'Authorization': f'Bearer {OPENAI_API_KEY}', 'Content-Type': 'application/json'
            }, json={
                'model': 'gpt-4o-mini', 'messages': [{'role':'system','content':'You are a helpful productivity assistant.'}, {'role':'user','content': payload.message}], 'max_tokens': 300
            }, timeout=15)
            data = resp.json()
            assistant_text = data['choices'][0]['message']['content']
        except Exception as e:
            assistant_text = 'AI service unavailable.'
    else:
        assistant_text = 'Thanks for the update — try splitting the task into 3 steps and setting deadlines.'
    ai.response = assistant_text
    db.commit()
    return {'ok': True, 'response': assistant_text}

@app.post('/create-subscription')
def create_subscription(req: SubscriptionReq, current_user: User = Depends(get_current_user)):
    db = SessionLocal()
    if req.provider == 'stripe':
        if not STRIPE_PRICE_ID or not STRIPE_SECRET_KEY:
            raise HTTPException(status_code=400, detail='Stripe not configured')
        customer = stripe.Customer.create(email=current_user.email, name=current_user.name)
        subscription = stripe.Subscription.create(customer=customer.id, items=[{'price': STRIPE_PRICE_ID}], payment_behavior='default_incomplete', expand=['latest_invoice.payment_intent'])
        # save customer id
        user = db.query(User).filter(User.id == current_user.id).first()
        user.stripe_customer_id = customer.id; user.payment_provider = 'stripe'; db.commit()
        return {'ok': True, 'subscription_id': subscription.id, 'client_secret': subscription.latest_invoice.payment_intent.client_secret, 'checkout_url': ''}
    elif req.provider == 'paypal':
        if not PAYPAL_PLAN_ID:
            raise HTTPException(status_code=400, detail='PayPal not configured')
        # Create agreement (simplified approach using billing agreements)
        agreement = paypalrestsdk.BillingAgreement({
            'name': 'Aziel Monthly Subscription',
            'description': 'Monthly subscription',
            'start_date': '2025-11-01T00:00:00Z',
            'plan': {'id': PAYPAL_PLAN_ID},
            'payer': {'payment_method': 'paypal'}
        })
        if agreement.create():
            user = db.query(User).filter(User.id == current_user.id).first()
            user.paypal_subscription_id = agreement.id; user.payment_provider = 'paypal'; db.commit()
            approval_url = ''
            for l in agreement.links:
                if l.rel == 'approval_url':
                    approval_url = l.href
            return {'ok': True, 'approval_url': approval_url}
        else:
            raise HTTPException(status_code=400, detail=agreement.error)
    else:
        raise HTTPException(status_code=400, detail='Unknown provider')

@app.get('/entrepreneur/status/{email}')
def subscription_status(email: str, current_user: User = Depends(get_current_user)):
    db = SessionLocal()
    user = db.query(User).filter(User.email == email).first()
    if not user:
        raise HTTPException(status_code=404, detail='User not found')
    return {'name': user.name, 'email': user.email, 'provider': user.payment_provider, 'status': user.subscription_status}

@app.get('/entrepreneur/renew/{email}')
def renew_subscription(email: str, current_user: User = Depends(get_current_user)):
    db = SessionLocal()
    user = db.query(User).filter(User.email == email).first()
    if not user:
        raise HTTPException(status_code=404, detail='User not found')
    if user.payment_provider == 'stripe':
        session = stripe.checkout.Session.create(payment_method_types=['card'], mode='subscription', line_items=[{'price': STRIPE_PRICE_ID, 'quantity':1}], customer=user.stripe_customer_id, success_url=f'{os.getenv("APP_DOMAIN")}/frontend/dashboard.html', cancel_url=f'{os.getenv("APP_DOMAIN")}/frontend/dashboard.html')
        return {'renewal_url': session.url}
    elif user.payment_provider == 'paypal':
        agreement = paypalrestsdk.BillingAgreement({
            'name': 'Aziel Monthly Subscription - Renewal',
            'description': 'Renew subscription',
            'start_date': '2025-11-01T00:00:00Z',
            'plan': {'id': PAYPAL_PLAN_ID},
            'payer': {'payment_method': 'paypal'}
        })
        if agreement.create():
            approval_url = ''
            for l in agreement.links:
                if l.rel == 'approval_url': approval_url = l.href
            return {'renewal_url': approval_url}
        else:
            raise HTTPException(status_code=400, detail=agreement.error)
    else:
        raise HTTPException(status_code=400, detail='No payment provider set')

# Webhooks simplified: stripe and paypal
@app.post('/webhooks/stripe')
async def stripe_webhook(request: Request, stripe_signature: str = Header(None)):
    payload = await request.body()
    try:
        event = stripe.Webhook.construct_event(payload, stripe_signature, STRIPE_WEBHOOK_SECRET)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
    db = SessionLocal()
    if event['type'] in ['customer.subscription.created', 'customer.subscription.updated', 'invoice.payment_succeeded']:
        subscription = event['data']['object']
        customer_id = subscription.get('customer') or subscription.get('customer_id')
        status = subscription.get('status', 'active')
        user = db.query(User).filter(User.stripe_customer_id == customer_id).first()
        if user:
            user.subscription_status = status
            db.commit()
    return {'ok': True}

@app.post('/webhooks/paypal')
async def paypal_webhook(request: Request):
    body = await request.json()
    event_type = body.get('event_type')
    subscription_id = body.get('resource', {}).get('id')
    db = SessionLocal()
    user = db.query(User).filter(User.paypal_subscription_id == subscription_id).first()
    if user and event_type in ['BILLING.SUBSCRIPTION.ACTIVATED', 'BILLING.SUBSCRIPTION.UPDATED']:
        user.subscription_status = 'active'; db.commit()
    return {'ok': True}
