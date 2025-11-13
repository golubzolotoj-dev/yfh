from fastapi import FastAPI, HTTPException, Header, Depends
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import Optional
import sys
import os

# Добавляем путь к боту
sys.path.append(os.path.join(os.path.dirname(__file__), '../../aibot'))

from database import (
    get_user_subscription, 
    get_user_stats,
    save_message_to_history,
    decrement_user_messages,
    decrement_user_images,
    db
)
from services.polza_api import PolzaAPI
from config import settings, SUBSCRIPTION_TIERS

app = FastAPI(title="Korixxx Mini App API")

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://vite-react-black-theta-11.vercel.app",
        "http://localhost:5173",
        "http://localhost:3000"
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Models
class ChatRequest(BaseModel):
    message: str
    model: str
    user_id: int
    image: Optional[str] = None  # Base64 encoded image for editing

class ChatResponse(BaseModel):
    response: str
    model: str
    image_url: Optional[str] = None

# Telegram WebApp auth
def verify_telegram_auth(authorization: str = Header(None)):
    if not authorization or not authorization.startswith('tma '):
        raise HTTPException(status_code=401, detail="Unauthorized")
    # В продакшене здесь должна быть проверка подписи Telegram
    return True

# Endpoints
@app.get("/")
async def root():
    return {"status": "ok", "service": "Korixxx Mini App API"}

@app.get("/api/profile/{user_id}")
async def get_profile(
    user_id: int,
    authorized: bool = Depends(verify_telegram_auth)
):
    """Получить профиль пользователя"""
    try:
        user = await db.get_user(user_id)
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        subscription = await get_user_subscription(user_id)
        stats = await get_user_stats(user_id)
        
        # Получаем доступные модели для тира пользователя
        tier = subscription.get('tier', 'free')
        
        # Для админов - все модели из всех тиров
        if user_id in settings.admin_list:
            all_models = set()
            for tier_data in SUBSCRIPTION_TIERS.values():
                all_models.update(tier_data.get('models', []))
            available_models = sorted(list(all_models))
        else:
            tier_config = SUBSCRIPTION_TIERS.get(tier, SUBSCRIPTION_TIERS['free'])
            available_models = tier_config.get('models', [])
        
        return {
            "user_id": user_id,
            "username": user.get('username'),
            "tier": tier,
            "kcoin_balance": user.get('kcoin_balance', 0),
            "messages_left": subscription.get('messages_left'),
            "messages_total": subscription.get('messages_total'),
            "images_left": subscription.get('images_left'),
            "images_total": subscription.get('images_total'),
            "expires_at": subscription.get('expires_at'),
            "current_model": subscription.get('current_model'),
            "messages_used": stats.get('total_messages', 0),
            "images_used": stats.get('total_images', 0),
            "available_models": available_models
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/chat", response_model=ChatResponse)
async def chat(
    request: ChatRequest,
    authorized: bool = Depends(verify_telegram_auth)
):
    """Отправить сообщение AI"""
    try:
        # Проверяем подписку
        subscription = await get_user_subscription(request.user_id)
        if not subscription:
            raise HTTPException(status_code=403, detail="No active subscription")
        
        # Проверяем лимиты
        if subscription.get('messages_left', 0) <= 0:
            # Проверяем, не админ ли
            if request.user_id not in settings.admin_list:
                raise HTTPException(status_code=403, detail="Message limit exceeded")
        
        # Проверяем, это генерация/редактирование изображения или текст
        if request.model == "seedream-v4":
            polza = PolzaAPI()
            
            try:
                # Если есть прикрепленное изображение - редактируем его
                if request.image:
                    # Редактирование изображения
                    image_url = await polza.edit_image(
                        image_url=request.image,
                        prompt=request.message,
                        model="seedream-v4-edit"
                    )
                    
                    if not image_url:
                        raise HTTPException(
                            status_code=500, 
                            detail="Не удалось отредактировать изображение. Попробуйте другое изображение или запрос."
                        )
                    
                    response_text = f"Изображение отредактировано: {request.message}"
                else:
                    # Генерация нового изображения
                    # Улучшаем промпт если он слишком короткий
                    prompt = request.message
                    if len(prompt.split()) < 3:
                        prompt = f"High quality, detailed image of {prompt}, professional photography, 4K"
                    
                    image_url = await polza.generate_image(
                        prompt=prompt
                    )
                    
                    if not image_url:
                        raise HTTPException(
                            status_code=500, 
                            detail="Не удалось сгенерировать изображение. Попробуйте изменить запрос или повторить позже."
                        )
                    
                    response_text = f"Изображение сгенерировано по запросу: {request.message}"
                
                # Сохраняем в историю
                await save_message_to_history(request.user_id, "user", request.message, "seedream-v4")
                await save_message_to_history(request.user_id, "assistant", f"[Изображение: {request.message}]", "seedream-v4")
                
                # Уменьшаем счетчик изображений (не для админов)
                if request.user_id not in settings.admin_list:
                    await decrement_user_images(request.user_id)
                
                return ChatResponse(
                    response=response_text,
                    model="seedream-v4",
                    image_url=image_url
                )
            except HTTPException:
                raise
            except Exception as e:
                raise HTTPException(
                    status_code=500,
                    detail=f"Ошибка работы с изображением: {str(e)}"
                )
        else:
            # Текстовый ответ
            polza = PolzaAPI()
            response, used_model = await polza.send_message(
                model=request.model,
                message=request.message,
                user_id=request.user_id
            )
            
            # Сохраняем в историю
            await save_message_to_history(request.user_id, "user", request.message, used_model)
            await save_message_to_history(request.user_id, "assistant", response, used_model)
            
            # Уменьшаем счетчик (не для админов)
            if request.user_id not in settings.admin_list:
                await decrement_user_messages(request.user_id)
            
            return ChatResponse(response=response, model=used_model)
        
    except HTTPException as e:
        raise e
    except Exception as e:
        import traceback
        error_detail = f"{str(e)}\n{traceback.format_exc()}"
        print(f"Error in chat endpoint: {error_detail}")
        raise HTTPException(status_code=500, detail=str(e))

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
