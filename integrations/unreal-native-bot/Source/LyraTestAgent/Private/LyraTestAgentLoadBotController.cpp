#include "LyraTestAgentLoadBotController.h"
#include "LyraTestAgentNativeBot.h"
#include "Engine/GameInstance.h"
#include "Engine/World.h"
#include "GameFramework/PlayerController.h"

FLyraTestAgentLoadBotController::FLyraTestAgentLoadBotController(UGameInstance* GI, FEventSink Sink)
    : GameInstance(GI), EventSink(MoveTemp(Sink)) {}

FLyraTestAgentLoadBotController::~FLyraTestAgentLoadBotController() { Stop(false); }

void FLyraTestAgentLoadBotController::Start(const FLyraTestAgentLoadBotConfig& InConfig)
{
    Stop(false);
    Config = InConfig;
    StartedAt = FPlatformTime::Seconds();
    TickerHandle = FTSTicker::GetCoreTicker().AddTicker(FTickerDelegate::CreateRaw(this, &FLyraTestAgentLoadBotController::Tick));
}

void FLyraTestAgentLoadBotController::Stop(bool bEmitEvent)
{
    if (TickerHandle.IsValid()) FTSTicker::GetCoreTicker().RemoveTicker(TickerHandle);
    TickerHandle.Reset();
    if (Component.IsValid())
    {
        Component->Stop();
        Component->DestroyComponent();
    }
    Component.Reset();
    if (bEmitEvent && EventSink) EventSink(TEXT("load_bot_stopped"), TEXT("native Lyra behavior tree stopped"), -1);
}

bool FLyraTestAgentLoadBotController::Tick(float)
{
    if (Component.IsValid())
    {
        if (Component->IsRunning()) return true;
        Component->DestroyComponent();
        Component.Reset();
        TickerHandle.Reset();
        return false;
    }
    UGameInstance* GI = GameInstance.Get();
    APlayerController* PC = GI && GI->GetWorld() ? GI->GetWorld()->GetFirstPlayerController() : nullptr;
    if (PC && PC->IsLocalController())
    {
        auto* Bot = NewObject<ULyraTestAgentNativeBotComponent>(PC);
        PC->AddInstanceComponent(Bot);
        Bot->RegisterComponent();
        Component = Bot;
        Bot->Start(Config, [this](const FString& Event, const FString& Detail, int32 Index)
        {
            if (EventSink) EventSink(Event, Detail, Index);
        });
    }
    else if (FPlatformTime::Seconds() - StartedAt >= Config.ReadyTimeoutSeconds)
    {
        if (EventSink) EventSink(TEXT("load_bot_failed"), TEXT("local PlayerController not ready"), 0);
        TickerHandle.Reset();
        return false;
    }
    return true;
}
