#pragma once
#include "Commandlets/Commandlet.h"
#include "GameFramework/PlayerController.h"
#include "GameFramework/Pawn.h"
#include "Teams/LyraTeamAgentInterface.h"
#include "LyraNativeBotValidationCommandlet.generated.h"

/** Checks the actual native asset graph and isolation of client adaptations. */
UCLASS()
class ULyraNativeBotValidationCommandlet : public UCommandlet
{
    GENERATED_BODY()
public:
    ULyraNativeBotValidationCommandlet();
    virtual int32 Main(const FString& Params) override;
};

/** Minimal actors used only by the commandlet's deterministic perception world. */
UCLASS(Transient, NotBlueprintable)
class ALyraBotPerceptionTestPlayer : public APlayerController, public ILyraTeamAgentInterface
{
    GENERATED_BODY()
public:
    virtual FGenericTeamId GetGenericTeamId() const override { return FGenericTeamId(1); }
};

UCLASS(Transient, NotBlueprintable)
class ALyraBotPerceptionTestPawn : public APawn, public ILyraTeamAgentInterface
{
    GENERATED_BODY()
public:
    ALyraBotPerceptionTestPawn();
    uint8 Team = 2;
    virtual FGenericTeamId GetGenericTeamId() const override { return FGenericTeamId(Team); }
    virtual FOnLyraTeamIndexChangedDelegate* GetOnTeamIndexChangedDelegate() override { return &TeamChanged; }
    UPROPERTY() FOnLyraTeamIndexChangedDelegate TeamChanged;
};
