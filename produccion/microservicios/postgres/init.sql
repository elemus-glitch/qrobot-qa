-- ============================================================================
-- SCRIPT DE INICIALIZACIÓN - PostgreSQL
-- Sistema: Asistente de Voz Gubernamental QRO
-- Versión: 2.0 - Con métricas detalladas
-- ============================================================================

-- ============================================================================
-- EXTENSIONES
-- ============================================================================
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS "pg_trgm";

-- ============================================================================
-- 1. CONTEXTO RAG (hot data - sin cambios)
-- ============================================================================
CREATE TABLE IF NOT EXISTS user_context (
    user_id VARCHAR(64) PRIMARY KEY,
    user_name VARCHAR(200) DEFAULT '',
    tramite_actual VARCHAR(100) DEFAULT '',
    tramite_anterior VARCHAR(100) DEFAULT '',  -- agregado para rewriter
    modalidad_actual VARCHAR(50) DEFAULT '',
    ultimo_aspecto VARCHAR(50) DEFAULT '',  -- FIX: aspecto conversacional anterior
    ultimas_queries JSONB DEFAULT '[]'::jsonb,  -- FIX: historial de queries (deque maxlen=4)
    vehiculo_foco JSONB,
    usuario_info JSONB,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

-- ============================================================================
-- 2. SESIONES (renombrado de conversation)
-- ============================================================================
CREATE TABLE IF NOT EXISTS sessions (
    session_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id VARCHAR(64) NOT NULL,
    started_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    ended_at TIMESTAMP WITH TIME ZONE,
    messages_count INTEGER DEFAULT 0,
    total_latency_ms INTEGER DEFAULT 0,
    categoria VARCHAR(50) DEFAULT 'vehicular'
);

-- ============================================================================
-- 3. QUERIES PROCESADAS (evolución de message)
-- ============================================================================
CREATE TABLE IF NOT EXISTS queries (
    query_id SERIAL PRIMARY KEY,
    session_id UUID NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    
    -- Input/Output
    role VARCHAR(16) NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    
    -- Métricas de procesamiento (solo para role='assistant')
    intent VARCHAR(100) DEFAULT '',
    intent_confidence FLOAT,
    
    -- Latencias por servicio (NULL = no usado)
    jina_latency_ms INTEGER,
    qwen_used BOOLEAN DEFAULT FALSE,
    qwen_latency_ms INTEGER,
    mistral_latency_ms INTEGER,
    
    -- Totales
    total_latency_ms INTEGER DEFAULT 0,
    used_api BOOLEAN DEFAULT FALSE,
    response_tokens INTEGER
);

-- ============================================================================
-- 4. LLAMADAS A APIS EXTERNAS
-- ============================================================================
CREATE TABLE IF NOT EXISTS api_calls (
    call_id SERIAL PRIMARY KEY,
    query_id INTEGER NOT NULL REFERENCES queries(query_id) ON DELETE CASCADE,
    session_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    
    -- Clasificación API (3 campos)
    api_category VARCHAR(50) NOT NULL,   -- 'appqro-vehicular', 'appqro-servicios'
    api_endpoint VARCHAR(255) NOT NULL,  -- '/external/citizen-info'
    api_name VARCHAR(100) NOT NULL,      -- 'Información Usuario'
    
    -- Métricas
    latency_ms INTEGER NOT NULL,
    success BOOLEAN DEFAULT TRUE,
    http_status INTEGER,
    error_message TEXT
);

-- ============================================================================
-- ÍNDICES
-- ============================================================================

-- user_context: PK ya es índice

-- sessions
CREATE INDEX IF NOT EXISTS idx_sessions_user_started 
    ON sessions(user_id, started_at DESC);

-- queries
CREATE INDEX IF NOT EXISTS idx_queries_session_created 
    ON queries(session_id, created_at);
    
CREATE INDEX IF NOT EXISTS idx_queries_intent 
    ON queries(intent, created_at DESC) WHERE intent != '';
    
CREATE INDEX IF NOT EXISTS idx_queries_used_api 
    ON queries(used_api, created_at DESC);

-- api_calls
CREATE INDEX IF NOT EXISTS idx_api_calls_query 
    ON api_calls(query_id);
    
CREATE INDEX IF NOT EXISTS idx_api_calls_category 
    ON api_calls(api_category, created_at DESC);
    
CREATE INDEX IF NOT EXISTS idx_api_calls_endpoint 
    ON api_calls(api_endpoint, created_at DESC);
    
CREATE INDEX IF NOT EXISTS idx_api_calls_category_success 
    ON api_calls(api_category, success, created_at DESC);

-- ============================================================================
-- TRIGGERS
-- ============================================================================

-- Trigger: Actualizar updated_at en user_context
CREATE OR REPLACE FUNCTION update_updated_at_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = CURRENT_TIMESTAMP;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_user_context_updated_at 
    BEFORE UPDATE ON user_context 
    FOR EACH ROW 
    EXECUTE FUNCTION update_updated_at_column();

-- Trigger: Auto-marcar used_api cuando se inserta api_call
CREATE OR REPLACE FUNCTION update_query_used_api()
RETURNS TRIGGER AS $$
BEGIN
    UPDATE queries 
    SET used_api = TRUE 
    WHERE query_id = NEW.query_id;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_api_call_updates_query
    AFTER INSERT ON api_calls
    FOR EACH ROW
    EXECUTE FUNCTION update_query_used_api();

-- ============================================================================
-- VISTAS DE ANALYTICS
-- ============================================================================

-- Vista: Estadísticas de sesiones
CREATE OR REPLACE VIEW v_session_stats AS
SELECT 
    s.session_id,
    s.user_id,
    s.started_at,
    s.ended_at,
    s.messages_count,
    s.total_latency_ms,
    COUNT(q.query_id) as actual_message_count,
    COUNT(CASE WHEN q.used_api THEN 1 END) as queries_with_api,
    MIN(q.created_at) as first_message_at,
    MAX(q.created_at) as last_message_at
FROM sessions s
LEFT JOIN queries q ON s.session_id = q.session_id
GROUP BY s.session_id;

-- Vista: Estadísticas por usuario
CREATE OR REPLACE VIEW v_user_stats AS
SELECT 
    uc.user_id,
    uc.user_name,
    uc.tramite_actual,
    COUNT(DISTINCT s.session_id) as total_sessions,
    COUNT(q.query_id) as total_queries,
    AVG(q.total_latency_ms) as avg_latency_ms,
    MAX(s.started_at) as last_session_at
FROM user_context uc
LEFT JOIN sessions s ON uc.user_id = s.user_id
LEFT JOIN queries q ON s.session_id = q.session_id
GROUP BY uc.user_id, uc.user_name, uc.tramite_actual;

-- Vista: Top intents
CREATE OR REPLACE VIEW v_top_intents AS
SELECT 
    intent,
    COUNT(*) as total_queries,
    COUNT(DISTINCT session_id) as unique_sessions,
    AVG(total_latency_ms) as avg_latency_ms,
    COUNT(CASE WHEN used_api THEN 1 END) as queries_with_api
FROM queries
WHERE intent != '' AND role = 'assistant'
GROUP BY intent
ORDER BY total_queries DESC;

-- Vista: Métricas de APIs
CREATE OR REPLACE VIEW v_api_metrics AS
SELECT 
    api_category,
    api_name,
    api_endpoint,
    COUNT(*) as total_calls,
    COUNT(DISTINCT session_id) as unique_sessions,
    AVG(latency_ms) as avg_latency_ms,
    SUM(CASE WHEN success THEN 1 ELSE 0 END)::FLOAT / COUNT(*) * 100 as success_rate_pct
FROM api_calls
GROUP BY api_category, api_name, api_endpoint
ORDER BY total_calls DESC;

-- ============================================================================
-- FUNCIONES ÚTILES
-- ============================================================================

-- Función: Historial de conversación
CREATE OR REPLACE FUNCTION get_conversation_history(p_session_id UUID)
RETURNS TABLE (
    query_id INTEGER,
    role VARCHAR,
    content TEXT,
    created_at TIMESTAMP WITH TIME ZONE,
    intent VARCHAR,
    total_latency_ms INTEGER
) AS $$
BEGIN
    RETURN QUERY
    SELECT 
        q.query_id,
        q.role,
        q.content,
        q.created_at,
        q.intent,
        q.total_latency_ms
    FROM queries q
    WHERE q.session_id = p_session_id
    ORDER BY q.created_at;
END;
$$ LANGUAGE plpgsql;

-- Función: Estadísticas generales del sistema
CREATE OR REPLACE FUNCTION get_general_stats()
RETURNS TABLE (
    total_users BIGINT,
    total_sessions BIGINT,
    total_queries BIGINT,
    queries_with_api BIGINT,
    avg_latency_ms NUMERIC,
    total_api_calls BIGINT
) AS $$
BEGIN
    RETURN QUERY
    SELECT 
        COUNT(DISTINCT uc.user_id)::BIGINT as total_users,
        COUNT(DISTINCT s.session_id)::BIGINT as total_sessions,
        COUNT(q.query_id)::BIGINT as total_queries,
        COUNT(CASE WHEN q.used_api THEN 1 END)::BIGINT as queries_with_api,
        AVG(q.total_latency_ms) as avg_latency_ms,
        COUNT(ac.call_id)::BIGINT as total_api_calls
    FROM user_context uc
    LEFT JOIN sessions s ON uc.user_id = s.user_id
    LEFT JOIN queries q ON s.session_id = q.session_id
    LEFT JOIN api_calls ac ON q.query_id = ac.query_id;
END;
$$ LANGUAGE plpgsql;

-- Función: Top trámites consultados (últimos N días)
CREATE OR REPLACE FUNCTION get_top_tramites(days INTEGER DEFAULT 30)
RETURNS TABLE (
    intent VARCHAR,
    total_consultas BIGINT,
    usuarios_unicos BIGINT,
    latencia_promedio NUMERIC
) AS $$
BEGIN
    RETURN QUERY
    SELECT 
        q.intent,
        COUNT(*)::BIGINT as total_consultas,
        COUNT(DISTINCT q.session_id)::BIGINT as usuarios_unicos,
        AVG(q.total_latency_ms) as latencia_promedio
    FROM queries q
    WHERE q.intent != '' 
      AND q.role = 'assistant'
      AND q.created_at > NOW() - (days || ' days')::INTERVAL
    GROUP BY q.intent
    ORDER BY total_consultas DESC;
END;
$$ LANGUAGE plpgsql;

-- ============================================================================
-- DATOS DE PRUEBA (comentar en producción)
-- ============================================================================

INSERT INTO user_context (user_id, user_name, tramite_actual, vehiculo_foco, usuario_info)
VALUES (
    'test_user_001',
    'Usuario de Prueba',
    'alta_vehiculo',
    '{"placa": "TEST123", "modelo": "2020"}'::jsonb,
    '{"email": "test@example.com"}'::jsonb
) ON CONFLICT (user_id) DO NOTHING;

-- ============================================================================
-- LOG DE INICIALIZACIÓN
-- ============================================================================

DO $$
BEGIN
    RAISE NOTICE ' Base de datos inicializada correctamente';
    RAISE NOTICE '  - Tablas: user_context, sessions, queries, api_calls';
    RAISE NOTICE '  - Vistas: v_session_stats, v_user_stats, v_top_intents, v_api_metrics';
    RAISE NOTICE '  - Funciones: get_conversation_history, get_general_stats, get_top_tramites';
    RAISE NOTICE '  - Triggers: auto-update updated_at, auto-mark used_api';
END $$;