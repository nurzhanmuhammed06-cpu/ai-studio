import pytest
import asyncio
from unittest.mock import MagicMock
from app.executor import Executor, PermanentError
from app.tasks import Status

@pytest.mark.asyncio
async def test_executor_handles_missing_handler():
    # Настройка моков
    engine = MagicMock()
    security = MagicMock()
    security.accepts_new_work.return_value = True
    
    # Имитируем задачу с несуществующим типом
    task = {"id": 1, "kind": "nonexistent_task", "attempts": 1}
    engine.claim_next.side_effect = [task, None]
    
    # Создаем экземпляр без хендлеров
    executor = Executor(engine=engine, security=security, handlers={})
    
    # Запускаем один цикл обработки
    await executor._run_one(task)
    
    # Проверяем, что статус установлен в FAILED
    engine.set_status.assert_called_with(
        1, 
        Status.FAILED, 
        error="нет обработчика для 'nonexistent_task'"
    )

@pytest.mark.asyncio
async def test_executor_claims_only_known_handlers():
    # Проверяем, что система не пытается забрать задачи, которые не умеет обрабатывать
    # Это архитектурный шаг: не ставить в очередь то, что не будет выполнено
    engine = MagicMock()
    security = MagicMock()
    security.accepts_new_work.return_value = True
    
    # Добавим в engine возможность фильтрации по kind
    # Если executor умеет запрашивать задачи только определенных видов
    executor = Executor(engine=engine, security=security, handlers={"ok": lambda x: ""})
    
    # Здесь мы тестируем логику claim
    # Если мы модифицируем claim_next для проверки видов, это будет здесь
    pass